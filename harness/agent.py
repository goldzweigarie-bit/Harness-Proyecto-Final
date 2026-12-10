"""The agent loops: text protocol (Milestone 1) and native tool calling (Milestone 3).

One tool (bash), linear message history, regex action parsing.
The model replies with reasoning plus exactly one ```bash block; the harness
runs it in the sandbox and sends the output back as the next user message.
The model ends the episode by sending a block whose only content is `submit`.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

SYSTEM_PROMPT = """You are an autonomous agent working inside a Linux sandbox.
Your working directory is /workspace.

Every reply must contain your brief reasoning followed by EXACTLY ONE command
in a fenced block:

```bash
<one shell command>
```

The command runs with bash in a fresh shell (no state is kept between commands
except the filesystem). You will receive its exit code and output.
When the task is finished, reply with a block containing only:

```bash
submit
```"""

ACTION_RE = re.compile(r"```bash\s*\n(.*?)\n?```", re.DOTALL)
MAX_OUTPUT_CHARS = 10_000  # crude cap; real truncation comes in Milestone 5


class FormatError(Exception):
    pass


def parse_action(text: str) -> str:
    """Return the single bash command in a model reply, or raise FormatError."""
    blocks = ACTION_RE.findall(text)
    if len(blocks) != 1:
        raise FormatError(
            f"Format error: expected exactly one ```bash block, found {len(blocks)}. "
            "Reply again with reasoning and exactly one ```bash block."
        )
    return blocks[0].strip()


def format_observation(returncode: int, output: str) -> str:
    if len(output) > MAX_OUTPUT_CHARS:
        half = MAX_OUTPUT_CHARS // 2
        output = f"{output[:half]}\n... [{len(output) - MAX_OUTPUT_CHARS} chars truncated] ...\n{output[-half:]}"
    return f"<returncode>{returncode}</returncode>\n<output>\n{output}\n</output>"


@dataclass
class Result:
    exit_status: str  # submitted | step_limit | error
    steps: int
    messages: list[dict]
    events: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0,
                                                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
    error: str | None = None
    final_answer: str | None = None
    compactions: list[dict] = field(default_factory=list)   # Milestone 5
    prompt_tokens: list[int] = field(default_factory=list)  # exact prompt size of each model request
    reasoning: list[dict] = field(default_factory=list)      # {"step", "text"} from thinking models


def run_agent(model, sandbox, task: str, max_steps: int = 30, cmd_timeout: int = 60) -> Result:
    messages = [{"role": "user", "content": task}]
    res = Result(exit_status="step_limit", steps=0, messages=messages)
    for step in range(1, max_steps + 1):
        res.steps = step
        t0 = time.monotonic()
        try:
            reply, usage = model.query(SYSTEM_PROMPT, messages)
        except Exception as e:  # API failures end the run but keep the trajectory
            res.exit_status, res.error = "error", f"{type(e).__name__}: {e}"
            break
        t_model = time.monotonic() - t0
        for k in res.usage:
            res.usage[k] += usage.get(k, 0)
        messages.append({"role": "assistant", "content": reply})
        event = {"step": step, "model_s": round(t_model, 3), "usage": usage}

        try:
            command = parse_action(reply)
        except FormatError as e:
            messages.append({"role": "user", "content": str(e)})
            res.events.append({**event, "format_error": True})
            continue

        if command == "submit":
            res.exit_status = "submitted"
            res.events.append({**event, "command": "submit"})
            break

        t1 = time.monotonic()
        try:
            rc, out = sandbox.execute(command, timeout=cmd_timeout)
        except Exception as e:  # sandbox died (e.g. Docker stopped): end the run, keep the trajectory
            res.exit_status, res.error = "error", f"sandbox: {type(e).__name__}: {e}"
            res.events.append({**event, "command": command})
            break
        event.update(command=command, returncode=rc, exec_s=round(time.monotonic() - t1, 3))
        res.events.append(event)
        messages.append({"role": "user", "content": format_observation(rc, out)})
    return res


# =============================================================== Milestone 3: native tool calling

TOOLS_SYSTEM_PROMPT = """You are an autonomous agent working inside a Linux sandbox with no network access.
Your working directory is /workspace. Use the tools to complete the task: read and inspect before you
change things, and check your work.{identity}
When the task is complete, reply with your final answer as plain text and make no tool call."""


def tools_system_prompt(identity: str | None) -> str:
    line = (f"\nYou act as identity '{identity}'. Company data tools only return what this identity may see; "
            "if access is denied, say so in your answer instead of trying to work around it.") if identity else ""
    return TOOLS_SYSTEM_PROMPT.format(identity=line)


def _short(value, limit: int = 300) -> str:
    s = value if isinstance(value, str) else repr(value)
    return s if len(s) <= limit else s[:limit] + f"... [{len(s) - limit} more chars]"


def run_agent_tools(model, tools: dict, ctx, task: str | None = None, max_steps: int = 30, *,
                    system: str | None = None, messages: list | None = None,
                    on_message=None, on_step=None, context=None, on_compact=None,
                    parallel: str = "safe", max_parallel: int = 8, on_reasoning=None) -> Result:

    """The loop with typed tools. One step = one model call plus the tool calls it requested.

    The model ends the run by answering without a tool call; that text is the final answer.

    Milestone 6:
      parallel      how the calls of one turn run: "safe" (default) runs reading tools at the same
                    time and writing tools alone; "all" runs every call at once; "off" runs them
                    one after another. See concurrency.py.
      max_parallel  at most this many tool calls run at the same time
      Sub-agents started by the `delegate` tool add their token usage to this run's usage.

    Milestone 4 hooks:
      messages    continue an existing conversation (resume) instead of starting from `task`
      on_message  called with every message appended (the session log)
      on_step     called with the step number after each completed step (workspace snapshot)
      ctx.audit   when set, every tool call is written to the audit log

    Milestone 5:
      context     a context.ContextConfig; before each model call the projected prompt size is
                  checked and, above the limit, older turns are compacted into a summary
      on_compact  called with the compaction record (session log, audit log)
      on_reasoning  called with (step, text) when a thinking model returns a reasoning trace; the
                  trace is recorded but never sent back to the model
    """
    from .concurrency import run_calls  # local import keeps the text protocol free of tool code

    system = system or tools_system_prompt(ctx.identity)
    tool_list = list(tools.values())
    if messages is None:
        messages = []
    res = Result(exit_status="step_limit", steps=0, messages=messages)

    def add(msg: dict) -> None:
        messages.append(msg)
        if on_message:
            on_message(msg)

    if not messages:
        add({"role": "user", "content": task})
    from .context import ContextTracker, compact, estimate
    from .models import tool_specs_anthropic
    tracker = ContextTracker(base=estimate(system) + estimate(tool_specs_anthropic(tool_list)))
    for step in range(1, max_steps + 1):
        res.steps = step
        compaction = None
        if context is not None and context.mode != "off" and tracker.projected(messages) > context.limit:
            projected = tracker.projected(messages)
            compaction = compact(model, messages, context)
            if compaction:
                compaction.update(step=step, projected_before=projected, limit=context.limit)
                tracker.reset()
                for k in res.usage:
                    res.usage[k] += compaction["summary_usage"].get(k, 0)
                res.compactions.append({k: v for k, v in compaction.items() if k != "first"})
                if on_compact:
                    on_compact(compaction)
        t0 = time.monotonic()
        try:
            turn = model.query_tools(system, messages, tool_list)
        except Exception as e:
            res.exit_status, res.error = "error", f"{type(e).__name__}: {e}"
            break
        sent = tracker.record(turn.usage, len(messages))
        res.prompt_tokens.append(sent)
        event = {"step": step, "model_s": round(time.monotonic() - t0, 3), "usage": turn.usage,
                 "prompt_tokens": sent, "stop_reason": turn.stop_reason, "calls": []}
        if compaction:
            event["compacted"] = {k: compaction[k] for k in ("removed_messages", "method", "projected_before")}
        if turn.reasoning:
            event["reasoning_chars"] = len(turn.reasoning)
            res.reasoning.append({"step": step, "text": turn.reasoning})
            if on_reasoning:
                on_reasoning(step, turn.reasoning)
        for k in res.usage:
            res.usage[k] += turn.usage.get(k, 0)

        if not turn.calls:
            if turn.stop_reason == "max_tokens":      # cut off mid-answer: ask it to continue
                add({"role": "assistant", "content": turn.content or [{"type": "text", "text": "(cut off)"}]})
                add({"role": "user", "content": "Your reply was cut off. Continue."})
                res.events.append(event)
                continue
            add({"role": "assistant", "content": turn.content or [{"type": "text", "text": "(empty)"}]})
            res.exit_status, res.final_answer = "completed", turn.text
            res.events.append(event)
            if on_step:
                on_step(step)
            break

        add({"role": "assistant", "content": turn.content})
        t1 = time.monotonic()
        records = run_calls(turn.calls, tools, ctx, mode=parallel, max_parallel=max_parallel)
        event["tools_s"] = round(time.monotonic() - t1, 3)              # wall time of all the calls
        event["tools_sum_s"] = round(sum(r["exec_s"] for r in records), 3)  # what sequential would take
        results = []
        for rec in records:                     # call order, whatever order they finished in
            call, out = rec["call"], rec["result"]
            if getattr(ctx, "audit", None) is not None:
                from .audit import log_tool_call
                log_tool_call(ctx, step, call, out, rec["denials"], rec["exec_s"])
            for sub in rec["subagents"]:
                for k in res.usage:
                    res.usage[k] += sub.get("usage", {}).get(k, 0)
            event["calls"].append({"name": call.name, "input": _short(call.input), "is_error": out.is_error,
                                   "exec_s": rec["exec_s"], "started": rec["started"], "ended": rec["ended"],
                                   "result": _short(out.content, 200)})
            results.append({"type": "tool_result", "tool_use_id": call.id, "content": out.content,
                            "is_error": out.is_error})
        add({"role": "user", "content": results})
        res.events.append(event)
        if on_step:
            on_step(step)
    return res
