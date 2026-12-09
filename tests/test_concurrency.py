"""Milestone 6: concurrent tool calls, sub-agents with a semaphore, retries with jitter.
No network or Docker needed: LocalSandbox, fake tools that sleep, and a thread-safe fake model."""
import io
import threading
import time
import urllib.error
from pathlib import Path

import pytest

from harness import models
from harness.agent import run_agent_tools
from harness.audit import AuditLog, verify
from harness.checks import evaluate
from harness.concurrency import ConcurrencyConfig, plan_batches, run_calls
from harness.models import ScriptedModel, ToolCall, Turn, _usage, assistant_content
from harness.run import run_task
from harness.sandbox import LocalSandbox
from harness.subagents import make_delegate_tool
from harness.tasks import load_task
from harness.tools import GENERAL_TOOLS, Tool, ToolContext, ToolError

ROOT = Path(__file__).resolve().parents[1]
ANY = {"type": "object"}


class Gauge:
    """Counts how many tool calls are inside a block at the same time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.now = self.peak = 0

    def __enter__(self):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)

    def __exit__(self, *exc):
        with self.lock:
            self.now -= 1


def slow_tool(name, seconds, gauge, safe=True):
    def fn(ctx, x=""):
        with gauge:
            time.sleep(seconds)
        return f"{name}:{x}"
    return Tool(name, name, ANY, fn, parallel_safe=safe)


def calls(*pairs):
    return [ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(pairs)]


# ------------------------------------------------------------------ planning

def test_plan_batches_keeps_order_and_isolates_writers():
    tools = {"read": GENERAL_TOOLS["read"], "edit": GENERAL_TOOLS["edit"], "bash": GENERAL_TOOLS["bash"]}
    cs = calls(("read", {}), ("read", {}), ("edit", {}), ("read", {}), ("read", {}), ("bash", {}), ("nope", {}))
    assert plan_batches(cs, tools, "safe") == [[0, 1], [2], [3, 4], [5], [6]]
    assert plan_batches(cs, tools, "all") == [[0, 1, 2, 3, 4, 5, 6]]
    assert plan_batches(cs, tools, "off") == [[i] for i in range(7)]
    with pytest.raises(ValueError):
        plan_batches(cs, tools, "fast")


# ------------------------------------------------------------------ concurrent tool calls

def test_reading_calls_overlap_and_results_stay_in_order():
    g = Gauge()
    tools = {"slow": slow_tool("slow", 0.3, g)}
    cs = calls(*[("slow", {"x": str(i)}) for i in range(4)])
    t0 = time.monotonic()
    recs = run_calls(cs, tools, ToolContext(sandbox=None), mode="safe")
    wall = time.monotonic() - t0
    assert [r["result"].content for r in recs] == ["slow:0", "slow:1", "slow:2", "slow:3"]
    assert g.peak == 4 and wall < 0.9, (g.peak, wall)          # sequential would be 1.2 s


def test_off_mode_is_sequential():
    g = Gauge()
    tools = {"slow": slow_tool("slow", 0.1, g)}
    t0 = time.monotonic()
    run_calls(calls(*[("slow", {})] * 3), tools, ToolContext(sandbox=None), mode="off")
    assert g.peak == 1 and time.monotonic() - t0 >= 0.3


def test_writing_calls_never_overlap_in_safe_mode():
    g = Gauge()
    tools = {"r": slow_tool("r", 0.15, g), "w": slow_tool("w", 0.15, g, safe=False)}
    recs = run_calls(calls(("r", {}), ("r", {}), ("w", {}), ("r", {})), tools, ToolContext(sandbox=None))
    w = recs[2]
    for i in (0, 1, 3):   # the write starts after the reads before it and ends before the read after it
        assert recs[i]["ended"] <= w["started"] or recs[i]["started"] >= w["ended"]
    assert recs[0]["started"] < recs[1]["ended"] and recs[1]["started"] < recs[0]["ended"]   # reads overlapped


def test_semaphore_caps_tool_calls():
    g = Gauge()
    tools = {"slow": slow_tool("slow", 0.1, g)}
    run_calls(calls(*[("slow", {})] * 6), tools, ToolContext(sandbox=None), max_parallel=2)
    assert g.peak == 2


def test_each_call_gets_its_own_refusals():
    def deny(ctx, x):
        time.sleep(0.05 * (3 - int(x)))      # finish in reverse order
        ctx.denials.append({"tool": "deny", "denied": [x]})
        return "no"
    tools = {"deny": Tool("deny", "", ANY, deny, parallel_safe=True)}
    ctx = ToolContext(sandbox=None)
    recs = run_calls(calls(*[("deny", {"x": str(i)}) for i in range(3)]), tools, ctx)
    assert [r["denials"] for r in recs] == [[{"tool": "deny", "denied": [str(i)]}] for i in range(3)]
    assert [d["denied"] for d in ctx.denials] == [["0"], ["1"], ["2"]]    # merged in call order


def test_parallel_spills_get_distinct_files():
    with LocalSandbox() as sb:
        sb.execute("seq 1 3000 > a.txt; seq 5001 8000 > b.txt")
        ctx = ToolContext(sandbox=sb, max_result_chars=1000)
        recs = run_calls(calls(("read", {"path": "a.txt"}), ("read", {"path": "b.txt"})), GENERAL_TOOLS, ctx)
        paths = sorted(p for r in recs for p in ("001-read.txt", "002-read.txt") if p in r["result"].content)
        assert paths == ["001-read.txt", "002-read.txt"] and ctx.spills == 2
        assert sb.execute("head -1 .nerv/out/001-read.txt .nerv/out/002-read.txt | grep -c '^ *1  '")[1].strip()


def test_loop_reports_parallel_timing_and_audits_in_order(tmp_path):
    g = Gauge()
    tools = {"slow": slow_tool("slow", 0.2, g)}
    audit = AuditLog(tmp_path / "audit.jsonl")
    model = ScriptedModel([{"calls": [("slow", {"x": "a"}), ("slow", {"x": "b"}), ("slow", {"x": "c"})]},
                           {"text": "done"}])
    res = run_agent_tools(model, tools, ToolContext(sandbox=None, audit=audit, session_id="s"), "x")
    ev = res.events[0]
    assert ev["tools_s"] < ev["tools_sum_s"] and ev["tools_sum_s"] >= 0.6
    recs = [r for r in audit.records() if r["event"] == "tool_call"]
    assert [r["input"]["x"] for r in recs] == ["a", "b", "c"] and verify(audit.path)[0]


# ------------------------------------------------------------------ sub-agents

class RoutedModel:
    """Thread-safe fake model. The reply depends only on the conversation it is given: the first
    user message picks a script (by keyword), the number of assistant turns so far picks the step.
    `think` seconds of fake latency per call; `gauge` counts concurrent conversations."""

    name = "routed"

    def __init__(self, scripts: dict, think: float = 0.0):
        self.scripts, self.think = scripts, think
        self.lock = threading.Lock()
        self.active: dict = {}
        self.peak = 0
        self.tools_seen: dict = {}

    def query_tools(self, system, messages, tools):
        first = messages[0]["content"]
        key = next(k for k in self.scripts if k in first)
        step = sum(1 for m in messages if m["role"] == "assistant")
        with self.lock:
            self.tools_seen[key] = [t.name for t in tools]
            self.active[key] = True
            self.peak = max(self.peak, len(self.active))
        time.sleep(self.think)
        script = self.scripts[key]
        r = script[step] if step < len(script) else {"text": "done"}
        if not r.get("calls"):
            with self.lock:
                self.active.pop(key, None)
        if r.get("raise"):
            raise RuntimeError(r["raise"])
        cs = [ToolCall(f"{key}_{step}_{i}", n, a) for i, (n, a) in enumerate(r.get("calls", []))]
        return Turn(r.get("text", ""), cs, "tool_use" if cs else "end_turn", _usage(10, 5),
                    assistant_content(r.get("text", ""), cs))


def coordinator_tools(model, max_subagents=3):
    tools = {"bash": GENERAL_TOOLS["bash"]}
    tools["delegate"] = make_delegate_tool(model, tools, system="sub", max_subagents=max_subagents)
    return tools


def test_delegate_runs_subagents_concurrently_and_merges_in_order():
    tasks = [{"name": n, "instruction": f"count {n}"} for n in ("alpha", "beta", "gamma", "delta")]
    scripts = {"coordinate": [{"calls": [("delegate", {"tasks": tasks})]}, {"text": "merged"}]}
    for n in ("alpha", "beta", "gamma", "delta"):
        scripts[f"count {n}"] = [{"calls": [("bash", {"command": f"echo {n}"})]}, {"text": f"{n} = {len(n)}"}]
    model = RoutedModel(scripts, think=0.15)
    ctx = ToolContext(sandbox=LocalSandbox())
    t0 = time.monotonic()
    res = run_agent_tools(model, coordinator_tools(model, max_subagents=2), ctx, "coordinate")
    wall = time.monotonic() - t0
    out = res.messages[2]["content"][0]["content"]
    assert [line.split("]")[1].split(":")[0].strip() for line in out.splitlines() if line.startswith("## [")] \
        == ["alpha", "beta", "gamma", "delta"]
    assert "alpha = 5" in out and "delta = 5" in out and res.final_answer == "merged"
    batch = ctx.subagents[0]
    assert batch["max_concurrent"] == 2 and batch["limit"] == 2        # the semaphore held
    assert batch["batch_wall_s"] < batch["sum_run_s"] * 0.75          # and they did overlap
    assert all(model.tools_seen[f"count {n}"] == ["bash"] for n in ("alpha", "beta"))   # no recursive delegate
    # usage: 2 coordinator calls + 4 sub-agents x 2 calls, 10 input tokens each
    assert res.usage["input_tokens"] == 10 * (2 + 8)
    assert wall < 4 * 2 * 0.15 + 0.6                                    # well under fully sequential


def test_a_failing_subagent_does_not_stop_the_others():
    scripts = {"coordinate": [{"calls": [("delegate", {"tasks": [{"instruction": "good one"},
                                                                {"instruction": "bad one"}]})]},
                              {"text": "ok"}],
               "good one": [{"text": "fine"}], "bad one": [{"raise": "API down"}]}
    model = RoutedModel(scripts)
    ctx = ToolContext(sandbox=LocalSandbox())
    res = run_agent_tools(model, coordinator_tools(model), ctx, "coordinate")
    out = res.messages[2]["content"][0]["content"]
    assert "completed" in out and "fine" in out and "error" in out and "API down" in out
    assert res.exit_status == "completed"


def test_subagent_refusals_reach_the_coordinator():
    def secret(ctx):
        ctx.denials.append({"tool": "secret", "denied": ["salary"]})
        raise ToolError("denied")
    scripts = {"coordinate": [{"calls": [("delegate", {"tasks": [{"instruction": "peek"}]})]}, {"text": "no"}],
               "peek": [{"calls": [("secret", {})]}, {"text": "denied"}]}
    model = RoutedModel(scripts)
    tools = {"secret": Tool("secret", "", ANY, secret)}
    tools["delegate"] = make_delegate_tool(model, tools, system="sub")
    ctx = ToolContext(sandbox=None, session_id="sess")
    run_agent_tools(model, tools, ctx, "coordinate")
    assert ctx.denials == [{"tool": "secret", "denied": ["salary"]}]
    assert ctx.subagents[0]["agents"][0]["id"].startswith("sub1-")


def test_delegate_validates_its_input():
    model = RoutedModel({"x": []})
    tool = make_delegate_tool(model, {}, system="sub")
    with pytest.raises(ToolError):
        tool.fn(ToolContext(sandbox=None), [])
    with pytest.raises(ToolError):
        tool.fn(ToolContext(sandbox=None), [{"name": "no instruction"}])


# ------------------------------------------------------------------ task 009 end to end

def test_task_009_passes_with_a_coordinator_and_three_subagents(tmp_path):
    files = ("gateway", "auth", "payments")
    tasks = [{"name": f, "instruction": f"triage logs/{f}.log"} for f in files]
    scripts = {}
    for f in files:
        scripts[f"triage logs/{f}.log"] = [
            {"calls": [("bash", {"command": f"grep -o 'code=E[0-9]*' logs/{f}.log | sort | uniq -c | sort -rn | head -1"}),
                       ("bash", {"command": f"grep -c level=ERROR logs/{f}.log"})]},
            {"text": f"{f} findings"}]
    report = ("# Triage 2026-12-07\n\npayments: E4031 x268; auth: E1001 x235; gateway: E3007 x172.\n"
              "Total ERROR lines: 779; most from payments; E4031 peaked at 14:12 UTC.\n\n"
              "Next step: check the payment provider for 14:05-14:24.\n")
    answer = ("gateway E3007 172, auth E1001 235, payments E4031 268. 779 ERROR lines in total, most from "
              "payments; E4031 peaked at 14:12 UTC.")
    scripts["Yesterday"] = [{"calls": [("delegate", {"tasks": tasks})]},
                            {"calls": [("write", {"path": "triage.md", "content": report})]},
                            {"text": answer}]
    model = RoutedModel(scripts)
    with LocalSandbox() as sb:
        traj = run_task(load_task(ROOT / "tasks" / "009-multi-log-triage"), model, sb, tmp_path,
                        concurrency=ConcurrencyConfig(max_subagents=3))
    assert traj["check"]["passed"], traj["check"]["results"]
    agents = traj["subagents"][0]["agents"]
    outputs = {a["name"]: a["messages"][2]["content"] for a in agents}
    assert "268 code=E4031" in outputs["payments"][0]["content"] and "333" in outputs["payments"][1]["content"]
    assert "235 code=E1001" in outputs["auth"][0]["content"] and "172 code=E3007" in outputs["gateway"][0]["content"]
    assert traj["concurrency"]["max_subagents"] == 3
    session = (Path(traj["path"]).parent / "session.jsonl").read_text()
    assert '"type": "subagents"' in session


def test_tool_called_check():
    msgs = [{"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "bash", "input": {}}]}]
    ok, res = evaluate([{"type": "tool_called", "tool": "delegate"}], None, "", msgs, [])
    assert not ok and res[0]["calls"] == 0
    msgs[0]["content"][0]["name"] = "delegate"
    assert evaluate([{"type": "tool_called", "tool": "delegate"}], None, "", msgs, [])[0]


# ------------------------------------------------------------------ 429 retries

def test_backoff_honours_retry_after_and_jitters():
    assert models.backoff(0, "3") == 3.0 and models.backoff(5, "999") == models.MAX_BACKOFF_S
    waits = {round(models.backoff(3), 6) for _ in range(50)}
    assert len(waits) > 40 and all(0 <= w <= 8 for w in waits)      # random, within 2**attempt


def test_post_json_retries_rate_limits(monkeypatch):
    responses = [429, 529, "ok"]
    slept = []

    def fake_urlopen(req, timeout):
        r = responses.pop(0)
        if r != "ok":
            raise urllib.error.HTTPError(req.full_url, r, "busy", {"retry-after": "0.5"} if r == 429 else {},
                                         io.BytesIO(b"busy"))
        return io.BytesIO(b'{"ok": true}')

    monkeypatch.setattr(models.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(models, "_sleep", slept.append)
    before = models.RETRY_STATS.snapshot()
    assert models._post_json("http://x", {}, {}) == {"ok": True}
    after = models.RETRY_STATS.snapshot()
    assert slept[0] == 0.5 and len(slept) == 2 and after["retries"] - before["retries"] == 2


def test_post_json_gives_up_after_retries(monkeypatch):
    def always_429(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 429, "busy", {}, io.BytesIO(b"slow down"))
    monkeypatch.setattr(models.urllib.request, "urlopen", always_429)
    monkeypatch.setattr(models, "_sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="HTTP 429"):
        models._post_json("http://x", {}, {}, retries=2)
