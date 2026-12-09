"""Milestone 6: sub-agents. A coordinator agent hands independent pieces of a task to helper agents
that run at the same time, then merges what they report.

The coordinator sees one extra tool, `delegate`:

    delegate({"tasks": [{"name": "payments", "instruction": "Count E4031 in logs/payments.log ..."},
                        {"name": "auth",     "instruction": "..."}]})

Each entry starts a sub-agent: the same agent loop (agent.run_agent_tools) with a fresh
conversation that holds only its instruction. Sub-agents run concurrently; an asyncio.Semaphore
lets at most `max_subagents` of them be busy at once, and the others wait their turn. The tool
returns every sub-agent's final answer, in the order the tasks were given, as one text: that is
the "merge" the coordinator reasons over.

What a sub-agent shares with its coordinator, and what it does not
-----------------------------------------------------------------
  shares   the sandbox (same /workspace), the identity (it can never see more than the coordinator),
           the audit log, the model, AGENTS.md conventions
  own      conversation, step budget, permission-refusal list, token usage
  never    the `delegate` tool: a sub-agent cannot start sub-agents (no runaway recursion)

Its token usage is added to the coordinator's run, its refusals to the coordinator's refusals
(so a `denied` check still sees them), and its tool calls are audited under the session id
"<coordinator session>/<sub-agent id>".
"""
from __future__ import annotations

import asyncio
import dataclasses
import time
import uuid

from .tools import Tool, ToolError

DEFAULT_MAX_SUBAGENTS = 3
DEFAULT_SUBAGENT_STEPS = 15
MAX_TASKS = 8

SUBAGENT_NOTE = """
You are a sub-agent: a coordinator gave you ONE part of a larger task, and other sub-agents work on
the other parts at the same time in the same /workspace. Do only your part. Do not modify files you
were not asked to change. Your final answer goes back to the coordinator, not to a person: make it
short and factual, with the exact numbers, names and file paths you found."""

DELEGATE_DESCRIPTION = (
    "Hand independent parts of the task to sub-agents that work AT THE SAME TIME, and get back all "
    "their answers. Use it when the work splits into pieces that do not depend on each other "
    "(one per file, per log source, per data question). Each instruction must be self-contained: the "
    "sub-agent sees nothing of this conversation. Sub-agents share /workspace and your tools, except "
    "delegate. Up to {max_tasks} tasks per call; at most {max_subagents} run at once.")


def _summary(rec: dict) -> str:
    head = f"## [{rec['index']}] {rec['name']}: {rec['exit_status']} in {rec['steps']} steps"
    if rec.get("error"):
        head += f" (error: {rec['error']})"
    return f"{head}\n{(rec.get('final_answer') or '(no answer)').strip()}"


def make_delegate_tool(model, tools: dict, *, system: str, max_subagents: int = DEFAULT_MAX_SUBAGENTS,
                       max_steps: int = DEFAULT_SUBAGENT_STEPS, parallel: str = "safe",
                       max_parallel: int = 8) -> Tool:
    """Build the `delegate` tool. `tools` is the coordinator's tool dict; it is read when the tool
    runs, so it may still be filled in after this call. `system` is the sub-agents' system prompt."""

    def run_subagent(ctx, index: int, task: dict, waited_since: float) -> dict:
        from .agent import run_agent_tools
        sub_tools = {k: v for k, v in tools.items() if k != "delegate"}
        sub_id = f"sub{index}-{uuid.uuid4().hex[:6]}"
        sub_ctx = dataclasses.replace(
            ctx, denials=[], subagents=[], spills=0,
            session_id=f"{ctx.session_id}/{sub_id}" if ctx.session_id else sub_id)
        started = time.monotonic()
        try:
            res = run_agent_tools(model, sub_tools, sub_ctx, task["instruction"], max_steps=max_steps,
                                  system=system, parallel=parallel, max_parallel=max_parallel)
            status, error, answer = res.exit_status, res.error, res.final_answer
            steps, usage, messages, events = res.steps, res.usage, res.messages, res.events
        except Exception as e:  # a crashed sub-agent must not take down the coordinator
            status, error, answer = "error", f"{type(e).__name__}: {e}", None
            steps, usage, messages, events = 0, {}, [], []
        ended = time.monotonic()
        return {"index": index, "id": sub_id, "name": task.get("name") or f"task {index}",
                "instruction": task["instruction"], "exit_status": status, "error": error,
                "final_answer": answer, "steps": steps, "usage": usage,
                "waited_s": round(started - waited_since, 3), "run_s": round(ended - started, 3),
                "started": started, "ended": ended,
                "denials": list(sub_ctx.denials), "events": events, "messages": messages}

    def delegate(ctx, tasks: list) -> str:
        if not tasks:
            raise ToolError("tasks must list at least one sub-task")
        if len(tasks) > MAX_TASKS:
            raise ToolError(f"at most {MAX_TASKS} tasks per delegate call, got {len(tasks)}")
        for i, t in enumerate(tasks, 1):
            if not isinstance(t, dict) or not isinstance(t.get("instruction"), str) or not t["instruction"].strip():
                raise ToolError(f"tasks[{i - 1}] needs a non-empty `instruction` string")

        async def main() -> list[dict]:
            sem = asyncio.Semaphore(max(1, max_subagents))
            asked = time.monotonic()

            async def one(i: int, task: dict) -> dict:
                async with sem:                  # wait here while max_subagents others are running
                    return await asyncio.to_thread(run_subagent, ctx, i, task, asked)

            return await asyncio.gather(*(one(i, t) for i, t in enumerate(tasks, 1)))

        t0 = time.monotonic()
        records = asyncio.run(main())
        wall = time.monotonic() - t0
        # how many sub-agents were running at the busiest moment (shows the semaphore at work)
        moments = sorted([(r["started"], 1) for r in records] + [(r["ended"], -1) for r in records],
                         key=lambda x: (x[0], x[1]))
        busy = peak = 0
        for _, d in moments:
            busy += d
            peak = max(peak, busy)
        for r in records:                                   # in task order: deterministic merge
            ctx.denials.extend(r["denials"])
            r["started"], r["ended"] = round(r["started"] - t0, 3), round(r["ended"] - t0, 3)
        ctx.subagents.append({"batch_wall_s": round(wall, 3), "max_concurrent": peak, "limit": max_subagents,
                              "sum_run_s": round(sum(r["run_s"] for r in records), 3),
                              "usage": _total_usage(records), "agents": records})
        head = (f"{len(records)} sub-agents finished in {wall:.1f}s (at most {peak} at once; "
                f"one after another would take ~{sum(r['run_s'] for r in records):.1f}s).")
        return head + "\n\n" + "\n\n".join(_summary(r) for r in records)

    schema = {
        "type": "object",
        "properties": {"tasks": {
            "type": "array", "description": "one entry per sub-agent",
            "items": {"type": "object", "required": ["instruction"],
                      "properties": {"name": {"type": "string", "description": "short label"},
                                     "instruction": {"type": "string", "description": "self-contained task"}}}}},
        "required": ["tasks"], "additionalProperties": False,
    }
    return Tool("delegate", DELEGATE_DESCRIPTION.format(max_tasks=MAX_TASKS, max_subagents=max_subagents),
                schema, delegate)


def _total_usage(records: list[dict]) -> dict:
    total: dict = {}
    for r in records:
        for k, v in (r.get("usage") or {}).items():
            total[k] = total.get(k, 0) + v
    return total
