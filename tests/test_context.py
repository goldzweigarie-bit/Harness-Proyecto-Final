"""Milestone 5: token accounting, prompt caching, output spilling, compaction, task setup."""
import json
from pathlib import Path

import pytest

import harness.models as models
from harness.audit import AuditLog
from harness.context import (ContextConfig, ContextTracker, compact, cut_index, estimate, mechanical_summary,
                             SUMMARY_HEADER)
from harness.models import AnthropicModel, ScriptedModel, prompt_tokens
from harness.run import resume_session, run_task
from harness.sandbox import LocalSandbox
from harness.sessions import Session
from harness.tasks import load_task
from harness.tools import GENERAL_TOOLS, ToolContext, run_tool

ROOT = Path(__file__).resolve().parents[1]


def task(tid):
    return load_task(ROOT / "tasks" / tid)


def convo(turns: int) -> list[dict]:
    """user task, then `turns` x (assistant tool_use, user tool_result)."""
    msgs = [{"role": "user", "content": "do the task"}]
    for i in range(turns):
        msgs.append({"role": "assistant", "content": [{"type": "text", "text": f"step {i}"},
                                                      {"type": "tool_use", "id": f"t{i}", "name": "bash",
                                                       "input": {"command": f"echo {i}"}}]})
        msgs.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}",
                                                  "content": f"output {i} " + "x" * 400, "is_error": i == 2}]})
    return msgs


def assert_well_formed(msgs):
    roles = [m["role"] for m in msgs]
    assert roles[0] == "user" and all(a != b for a, b in zip(roles, roles[1:])), roles
    uses = {b["id"] for m in msgs if m["role"] == "assistant" and isinstance(m["content"], list)
            for b in m["content"] if b["type"] == "tool_use"}
    results = {b["tool_use_id"] for m in msgs if m["role"] == "user" and isinstance(m["content"], list)
               for b in m["content"] if b["type"] == "tool_result"}
    assert results <= uses, results - uses


# ------------------------------------------------------------------ accounting and caching

def test_prompt_tokens_include_cache():
    assert prompt_tokens({"input_tokens": 21, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 188086}) == 188107
    assert estimate("x" * 400) == 101


def test_tracker_anchors_on_exact_counts():
    msgs = convo(3)
    t = ContextTracker(base=100)
    assert t.projected(msgs) == 100 + estimate(msgs)               # nothing exact yet: estimate it all
    t.record({"input_tokens": 5000, "output_tokens": 50}, n_messages_sent=4)
    assert t.projected(msgs[:5]) == 5050                            # the reply (index 4) is counted as output
    assert len(msgs[5:]) == 2 and t.projected(msgs) == 5050 + estimate(msgs[5:])
    assert t.history == [5000]


def test_anthropic_body_caches_and_usage_parses(monkeypatch):
    sent = {}

    def fake_post(url, headers, body, **kw):
        sent.update(body)
        return {"content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 12, "output_tokens": 3, "cache_creation_input_tokens": 0,
                          "cache_read_input_tokens": 4000}}

    monkeypatch.setattr(models, "_post_json", fake_post)
    turn = AnthropicModel(api_key="k").query_tools("S", [{"role": "user", "content": "x"}], [])
    assert sent["cache_control"] == {"type": "ephemeral"}
    assert turn.usage["cache_read_input_tokens"] == 4000 and prompt_tokens(turn.usage) == 4012
    sent.clear()
    AnthropicModel(api_key="k", cache=False).query_tools("S", [{"role": "user", "content": "x"}], [])
    assert "cache_control" not in sent


# ------------------------------------------------------------------ spilling long outputs

def test_long_bash_output_is_saved_and_pageable():
    with LocalSandbox() as sb:
        ctx = ToolContext(sandbox=sb, max_result_chars=2000)
        r = run_tool(GENERAL_TOOLS, ctx, "bash", {"command": "seq 1 5000"})
        assert len(r.content) <= 2000 and "/workspace/.nerv/out/001-bash.txt" in r.content
        assert r.content.splitlines()[1] == "1" and r.content.rstrip().endswith("5000")
        page = run_tool(GENERAL_TOOLS, ctx, "read", {"path": ".nerv/out/001-bash.txt", "offset": 2501, "limit": 2})
        assert page.content.splitlines()[:2] == ["2501  2500", "2502  2501"]
        assert sb.execute("wc -l < .nerv/out/001-bash.txt")[1].strip() == "5001"
        short = run_tool(GENERAL_TOOLS, ctx, "bash", {"command": "echo short"})
        assert short.content == "exit code 0\nshort\n" and ctx.spills == 1


def test_errors_are_spilled_too():
    with LocalSandbox() as sb:
        ctx = ToolContext(sandbox=sb, max_result_chars=1000)
        r = run_tool(GENERAL_TOOLS, ctx, "bash", {"command": "seq 1 3000; exit 2"})
        assert r.is_error and "exit code 2" in r.content and ".nerv/out/001-bash.txt" in r.content


# ------------------------------------------------------------------ compaction

def test_cut_keeps_pairs_and_alternation():
    msgs = convo(6)
    cut = cut_index(msgs, keep_turns=2)
    assert msgs[cut]["role"] == "assistant" and cut == 9
    assert cut_index(convo(2), keep_turns=4) is None


@pytest.mark.parametrize("keep", [0, 1, 2, 4])
def test_compact_leaves_a_valid_conversation(keep):
    msgs = convo(6)
    rec = compact(ScriptedModel([], summaries=["did six echo commands"]), msgs, ContextConfig(keep_turns=keep))
    assert_well_formed(msgs)
    assert msgs[0]["content"].startswith("do the task") and SUMMARY_HEADER in msgs[0]["content"]
    assert "did six echo commands" in msgs[0]["content"]
    assert len([m for m in msgs if m["role"] == "assistant"]) == keep
    assert rec["method"] == "model" and rec["estimated_after"] < rec["estimated_before"]


def test_mechanical_summary_and_fallback():
    msgs = convo(3)
    text = mechanical_summary(msgs[1:])
    assert 'bash {"command": "echo 0"} -> ok: output 0' in text and "echo 2\"} -> error" in text

    class Broken(ScriptedModel):
        def summarize(self, prompt):
            raise RuntimeError("API down")

    rec = compact(Broken([]), convo(5), ContextConfig(keep_turns=1))
    assert rec["method"] == "mechanical"


def _big_steps(n):
    """Scripted turns that report a growing prompt, so the tracker crosses the limit."""
    return [{"calls": [("bash", {"command": f"echo step {i}"})], "usage": {"inp": 3000 * (i + 1), "out": 50}}
            for i in range(n)] + [{"text": "finished", "usage": {"inp": 1000, "out": 10}}]


def test_loop_compacts_and_logs_it(tmp_path):
    audit = AuditLog(tmp_path / "audit.jsonl")
    model = ScriptedModel(_big_steps(6), summaries=["earlier: echoed steps 0-3"])
    cfg = ContextConfig(window=12_000, compact_at=0.75, keep_turns=2, mode="model")   # limit 9,000 tokens
    with LocalSandbox() as sb:
        traj = run_task(task("001-fizzbuzz"), model, sb, tmp_path, audit=audit, context=cfg)
    assert len(traj["compactions"]) >= 1
    first = traj["compactions"][0]
    assert first["projected_before"] > 9000 and first["method"] == "model"
    # the request after compaction carried the summary and only the kept turns
    after = model.seen[first["step"] - 1]
    assert SUMMARY_HEADER in after[0]["content"] and len([m for m in after if m["role"] == "assistant"]) == 2
    assert_well_formed(after)
    assert traj["prompt_tokens"][:3] == [3000, 6000, 9000] and traj["max_prompt_tokens"] >= 9000
    # the session replays to exactly what the model saw last; the audit log has the event
    s = Session.open(tmp_path, traj["session"])
    assert s.messages() == traj["messages"]
    assert any(r["type"] == "compact" for r in s.records())
    assert any(r["event"] == "compaction" for r in audit.records())


def test_no_compaction_when_off_or_small(tmp_path):
    for cfg in (ContextConfig(window=12_000, mode="off"), ContextConfig()):
        with LocalSandbox() as sb:
            traj = run_task(task("001-fizzbuzz"), ScriptedModel(_big_steps(6)), sb, tmp_path, context=cfg)
        assert traj["compactions"] == []


def test_resume_after_compaction_uses_compacted_history(tmp_path):
    t = task("001-fizzbuzz")
    t.max_steps = 6
    cfg = ContextConfig(window=12_000, keep_turns=2, mode="mechanical")
    with LocalSandbox() as sb:
        first = run_task(t, ScriptedModel(_big_steps(10)), sb, tmp_path, context=cfg)
    assert first["exit_status"] == "step_limit" and first["compactions"]
    model = ScriptedModel([{"text": "done"}])
    with LocalSandbox() as sb:
        resume_session(first["session"], model, sb, tmp_path)
    seen = model.seen[0]
    assert "mechanical summary" in seen[0]["content"] and seen == first["messages"]


# ------------------------------------------------------------------ task setup and task 008

def test_setup_runs_before_the_agent_and_hides_itself(tmp_path):
    model = ScriptedModel([{"calls": [("bash", {"command": "ls -a; wc -l logs/app.log"})]}, {"text": "x"}])
    with LocalSandbox() as sb:
        run_task(task("008-log-triage"), model, sb, tmp_path)
    listing = model.seen[1][-1]["content"][0]["content"]
    assert ".gen_logs.py" not in listing and "26875 logs/app.log" in listing


def test_task_008_passes_with_a_correct_triage(tmp_path):
    count = "grep -o 'code=E[0-9]*' logs/app.log | sort | uniq -c | sort -rn | head -3"
    svc = "grep 'code=E4031' logs/app.log | grep -o 'service=[a-z-]*' | sort | uniq -c"
    peak = "grep 'code=E4031' logs/app.log | cut -c12-16 | sort | uniq -c | sort -rn | head -2"
    report = ("# Triage 2026-12-07\n\nMost frequent error: E4031 (upstream provider timeout), 395 times.\n"
              "Mostly from payments (328); peak at 14:12 UTC (50 errors).\n\n"
              "Next step: check the payment provider's status and timeouts for 14:05-14:24.\n")
    script = [{"calls": [("bash", {"command": count}), ("bash", {"command": svc}), ("bash", {"command": peak})]},
              {"calls": [("write", {"path": "triage.md", "content": report})]},
              {"text": "E4031 occurred 395 times, mostly from payments, peaking at 14:12 UTC."}]
    model = ScriptedModel(script)
    with LocalSandbox() as sb:
        traj = run_task(task("008-log-triage"), model, sb, tmp_path)
    outputs = [b["content"] for b in model.seen[1][-1]["content"]]
    assert "395 code=E4031" in outputs[0] and "328 service=payments" in outputs[1] and "50 14:12" in outputs[2]
    assert traj["check"]["passed"], traj["check"]["results"]
