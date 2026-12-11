"""Milestone 6: measure the speedup of concurrency. No API key, no Docker, no tokens.

    python3 -m harness.bench_concurrency
    python3 -m harness.bench_concurrency --calls 8 --tool-s 0.5 --agents 6 --model-s 0.3

Part 1, tool calls: one turn with N reading calls that each take `tool-s` seconds (a stand-in for
a docker exec or a slow SQL query), run with --parallel off / safe and different caps.

Part 2, sub-agents: a coordinator delegates N sub-tasks; every model call takes `model-s` seconds
(a stand-in for API latency, which dominates real runs) and every sub-agent makes 3 model calls.
Run with max_subagents = 1 (sequential), 2, ... N.

Both use the real harness code (concurrency.run_calls, the delegate tool, the agent loop); only
the slow parts are simulated with sleep. Speedup = sequential time / concurrent time. The ideal
for a semaphore of k is about min(k, N); the gap is thread start-up and the coordinator's own
model calls, which no amount of concurrency removes (Amdahl's law).
"""
from __future__ import annotations

import argparse
import time

from .agent import run_agent_tools
from .concurrency import run_calls
from .models import ToolCall, Turn, _usage, assistant_content
from .subagents import make_delegate_tool
from .tools import Tool, ToolContext


class LatencyModel:
    """A fake model: each call sleeps `latency` seconds. The coordinator delegates n tasks;
    each sub-agent makes one tool call, then answers."""
    name = "latency"

    def __init__(self, n: int, latency: float):
        self.n, self.latency = n, latency

    def query_tools(self, system, messages, tools):
        time.sleep(self.latency)
        first = messages[0]["content"]
        step = sum(1 for m in messages if m["role"] == "assistant")
        if first == "coordinate":
            calls = [ToolCall("d", "delegate", {"tasks": [{"name": f"part {i}", "instruction": f"part {i}"}
                                                          for i in range(self.n)]})] if step == 0 else []
        else:
            calls = [ToolCall(f"w{step}", "work", {})] if step < 2 else []
        text = "" if calls else f"{first}: done"
        return Turn(text, calls, "tool_use" if calls else "end_turn", _usage(1, 1), assistant_content(text, calls))


def bench_tools(n: int, tool_s: float) -> list[tuple[str, float]]:
    tools = {"slow": Tool("slow", "", {"type": "object"}, lambda ctx: time.sleep(tool_s) or "ok", parallel_safe=True)}
    calls = [ToolCall(f"c{i}", "slow", {}) for i in range(n)]
    rows = []
    for label, mode, cap in [("off (sequential)", "off", 1)] + [(f"safe, max_parallel={k}", "safe", k)
                                                                for k in sorted({2, 4, n})]:
        t0 = time.monotonic()
        run_calls(calls, tools, ToolContext(sandbox=None), mode=mode, max_parallel=cap)
        rows.append((label, time.monotonic() - t0))
    return rows


def bench_subagents(n: int, model_s: float, tool_s: float) -> list[tuple[str, float]]:
    rows = []
    for k in sorted({1, 2, 4, n}):
        if k > n:
            continue
        model = LatencyModel(n, model_s)
        tools = {"work": Tool("work", "", {"type": "object"}, lambda ctx: time.sleep(tool_s) or "ok")}
        tools["delegate"] = make_delegate_tool(model, tools, system="sub", max_subagents=k)
        t0 = time.monotonic()
        run_agent_tools(model, tools, ToolContext(sandbox=None), "coordinate")
        rows.append((f"max_subagents={k}" + (" (sequential)" if k == 1 else ""), time.monotonic() - t0))
    return rows


def show(title: str, rows: list[tuple[str, float]]) -> None:
    base = rows[0][1]
    print(f"\n{title}")
    print(f"  {'setting':<28}{'time':>8}{'speedup':>9}")
    for label, t in rows:
        print(f"  {label:<28}{t:>7.2f}s{base / t:>8.2f}x")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Measure the speedup of concurrent tool calls and sub-agents")
    ap.add_argument("--calls", type=int, default=8, help="tool calls in one turn")
    ap.add_argument("--tool-s", type=float, default=0.5, help="seconds each tool call takes")
    ap.add_argument("--agents", type=int, default=6, help="sub-agents the coordinator starts")
    ap.add_argument("--model-s", type=float, default=0.3, help="seconds each model call takes")
    args = ap.parse_args(argv)
    show(f"1) {args.calls} tool calls of {args.tool_s}s in one turn", bench_tools(args.calls, args.tool_s))
    show(f"2) coordinator + {args.agents} sub-agents (model call {args.model_s}s, tool call {args.tool_s / 5:.2f}s)",
         bench_subagents(args.agents, args.model_s, args.tool_s / 5))


if __name__ == "__main__":
    main()
