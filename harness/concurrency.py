"""Milestone 6: running the tool calls of one turn concurrently.

When the model asks for several tools in one turn (read three files, run two SQL queries) the
calls do not depend on each other: the model wrote all of them before seeing any result. Until
Milestone 5 they ran one after another; here they run at the same time.

How
---
Tools are ordinary blocking functions (docker exec, sqlite3). Each one is sent to a worker thread
with asyncio.to_thread, and asyncio.gather waits for all of them. gather returns the results in
the order the calls were given, whatever order they finish in, so each tool_result still matches
its tool_use. An asyncio.Semaphore caps how many run at once.

Which calls may overlap
-----------------------
Reading tools (read, sql_query, search_docs) are marked parallel_safe. Tools that change the
workspace (write, edit, bash) are not: two edits of one file at the same time would lose one of
them. plan_batches() splits a turn into batches, keeping the model's order:

    [read a, read b, edit a, read c, sql x]  ->  [read a, read b] [edit a] [read c, sql x]

Calls in a batch run together; batches run one after another. mode="all" puts every call in one
batch (faster, but the model must not ask for conflicting writes), mode="off" runs everything in
order, as before Milestone 6.

Shared state
------------
Tools write into the ToolContext (permission refusals, spilled outputs, sub-agent records). If
concurrent calls appended to the same lists, the audit log could not tell whose refusal was
whose. So every call gets its own copy of the context (call_context), and after the batch the
copies are merged back IN CALL ORDER (merge_back). The result is the same as a sequential run.
"""
from __future__ import annotations

import asyncio
import dataclasses
import time

MODES = ("safe", "all", "off")
DEFAULT_MAX_PARALLEL = 8


def plan_batches(calls: list, tools: dict, mode: str = "safe") -> list[list[int]]:
    """Group call indexes into batches that may run concurrently. Keeps the model's order."""
    if mode not in MODES:
        raise ValueError(f"unknown parallel mode {mode!r} (use {', '.join(MODES)})")
    if mode == "off":
        return [[i] for i in range(len(calls))]
    if mode == "all":
        return [list(range(len(calls)))] if calls else []
    batches: list[list[int]] = []
    current: list[int] = []
    for i, call in enumerate(calls):
        tool = tools.get(call.name)
        safe = tool is not None and tool.parallel_safe and not call.error
        if safe:
            current.append(i)
            continue
        if current:
            batches.append(current)
            current = []
        batches.append([i])              # a writing call runs alone
    if current:
        batches.append(current)
    return batches


def call_context(ctx):
    """A copy of the context for one call: same sandbox, identity, audit log and spill counter,
    but its own lists, so concurrent calls never write into the same list."""
    return dataclasses.replace(ctx, denials=[], subagents=[], spills=0)


def merge_back(ctx, child) -> None:
    ctx.denials.extend(child.denials)
    ctx.subagents.extend(child.subagents)
    ctx.spills += child.spills


async def _run_batches(batches, run_one, max_parallel: int) -> list:
    sem = asyncio.Semaphore(max_parallel)
    results: dict[int, object] = {}

    async def guarded(i):
        async with sem:                                  # at most max_parallel threads busy
            return await asyncio.to_thread(run_one, i)

    for batch in batches:
        outs = await asyncio.gather(*(guarded(i) for i in batch))   # results in batch order
        results.update(zip(batch, outs))
    return [results[i] for i in sorted(results)]


def run_calls(calls: list, tools: dict, ctx, *, mode: str = "safe",
              max_parallel: int = DEFAULT_MAX_PARALLEL) -> list[dict]:
    """Run one turn's tool calls. Returns, in call order, one record per call:
    {"call", "result" (ToolResult), "exec_s", "denials" (refusals caused by this call),
     "subagents", "started", "ended"} — times relative to the start of the turn."""
    from .tools import ToolResult, run_tool

    t0 = time.monotonic()
    children = [call_context(ctx) for _ in calls]

    def run_one(i: int) -> dict:
        call, child = calls[i], children[i]
        start = time.monotonic()
        out = ToolResult(call.error, True) if call.error else run_tool(tools, child, call.name, call.input)
        end = time.monotonic()
        return {"call": call, "result": out, "exec_s": round(end - start, 3),
                "started": round(start - t0, 3), "ended": round(end - t0, 3)}

    batches = plan_batches(calls, tools, mode)
    if len(calls) <= 1 or all(len(b) == 1 for b in batches):
        records = [run_one(i) for i in range(len(calls))]          # nothing to overlap: no threads
    else:
        records = asyncio.run(_run_batches(batches, run_one, max(1, max_parallel)))
    for rec, child in zip(records, children):
        rec["denials"] = list(child.denials)
        rec["subagents"] = list(child.subagents)
        merge_back(ctx, child)
    return records


@dataclasses.dataclass
class ConcurrencyConfig:
    """Milestone 6 settings for one run (saved in the session, reused on resume)."""
    parallel: str = "safe"                  # tool calls of one turn: safe | all | off
    max_parallel: int = DEFAULT_MAX_PARALLEL  # tool calls running at once
    max_subagents: int = 3                  # sub-agents running at once (delegate tool)
    subagent_steps: int = 15                # step budget of each sub-agent
