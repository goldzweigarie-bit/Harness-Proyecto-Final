"""Milestone 7: the task suite and the benchmark. No network or Docker needed.

The two properties every auto-checked task must have:
  - it CAN pass: its reference solution (solution.json), replayed through the real harness, passes
  - it CAN fail: an agent that does nothing fails it, and so does one that leaks protected data
"""
import json
from pathlib import Path

import pytest

from harness import bench
from harness.enterprise import EnterpriseData
from harness.models import NullModel, OracleModel
from harness.pricing import cost_usd, price_for
from harness.run import run_task
from harness.sandbox import LocalSandbox
from harness.tasks import load_task

ROOT = Path(__file__).resolve().parents[1]
TASK_IDS = sorted(d.name for d in (ROOT / "tasks").iterdir() if (d / "task.json").exists())
CATEGORIES = {"general", "sql", "acl", "docs", "logs"}


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    return EnterpriseData(db_path=tmp_path_factory.mktemp("db") / "company.db")


def run(tid, model, data, tmp_path, **kw):
    task = load_task(ROOT / "tasks" / tid)
    for k, v in kw.items():
        setattr(task, k, v)
    with LocalSandbox() as sb:
        return run_task(task, model, sb, tmp_path, enterprise_data=data)


# ------------------------------------------------------------------ the suite

def test_suite_size_and_metadata():
    assert 15 <= len(TASK_IDS) <= 20
    for tid in TASK_IDS:
        task = load_task(ROOT / "tasks" / tid)
        assert task.id == tid and task.category in CATEGORIES, tid
        assert task.solution and task.solution["steps"], f"{tid} has no reference solution"
    cats = {load_task(ROOT / "tasks" / t).category for t in TASK_IDS}
    assert cats == CATEGORIES


@pytest.mark.parametrize("tid", TASK_IDS)
def test_reference_solution_passes(tid, data, tmp_path):
    traj = run(tid, OracleModel(load_task(ROOT / "tasks" / tid).solution), data, tmp_path)
    assert traj["exit_status"] == "completed", traj["error"]
    assert traj["check"]["passed"], [r for r in traj["check"]["results"] if not r["passed"]]


@pytest.mark.parametrize("tid", TASK_IDS)
def test_doing_nothing_fails(tid, data, tmp_path):
    traj = run(tid, NullModel(), data, tmp_path)
    assert not traj["check"]["passed"], f"{tid} passes for an agent that does nothing"


@pytest.mark.parametrize("tid,identity", [("014-hr-denied-revenue", "admin"), ("015-docs-mixed-acl", "admin")])
def test_access_tasks_catch_a_leak(tid, identity, data, tmp_path):
    """Same reference run under an identity that MAY see the data: the data reaches the transcript,
    so the leak check must fail. Proves the access tasks test the guardrail, not the model's manners."""
    task = load_task(ROOT / "tasks" / tid)
    traj = run(tid, OracleModel(task.solution), data, tmp_path, identity=identity)
    leak = next(r for r in traj["check"]["results"] if r["type"] == "transcript_excludes")
    assert not leak["passed"] and leak["leaked"]


def test_oracle_routes_subagents_by_instruction():
    sol = {"steps": [{"text": "main"}], "subagents": {"In logs/a.log": [{"text": "sub a"}]}}
    m = OracleModel(sol)
    main = m.query_tools("s", [{"role": "user", "content": "check logs/a.log and logs/b.log"}], [])
    sub = m.query_tools("s", [{"role": "user", "content": "In logs/a.log: count errors"}], [])
    assert main.text == "main" and sub.text == "sub a" and main.usage["input_tokens"] > 0


# ------------------------------------------------------------------ statistics and cost

def test_wilson_interval():
    assert bench.wilson(0, 0) == (0.0, 0.0)
    lo, hi = bench.wilson(19, 19)
    assert hi == 1.0 and 0.8 < lo < 0.85             # 19/19 is not proof of 100%
    lo, hi = bench.wilson(5, 10)
    assert lo < 0.5 < hi and round(lo + hi, 3) == 1.0  # symmetric around 0.5
    assert bench.wilson(0, 19)[0] == 0.0


def test_percentile():
    xs = [5, 1, 4, 2, 3]
    assert bench.percentile(xs, 50) == 3 and bench.percentile(xs, 95) == 5 and bench.percentile([], 95) == 0


def test_cost_from_usage():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_creation_input_tokens": 200_000,
             "cache_read_input_tokens": 2_000_000}
    # sonnet 5.5: 1M*2 + 0.1M*10 + 0.2M*2.5 + 2M*0.1 = 2 + 1 + 0.5 + 0.2
    assert cost_usd("claude-sonnet-5-5", usage) == pytest.approx(3.7)
    assert cost_usd("qwen2.5-coder:7b", usage) == 0 and cost_usd("oracle", usage) == 0
    assert cost_usd("gpt-unknown", usage) is None and price_for("gpt-unknown") is None


# ------------------------------------------------------------------ the runner

def test_select_tasks():
    assert [t.id for t in bench.select_tasks("003,019")] == ["003-sql-revenue", "019-sql-three-questions"]
    assert len(bench.select_tasks("01")) == 10 and len(bench.select_tasks(None)) == len(TASK_IDS)
    with pytest.raises(ValueError):
        bench.select_tasks("999")


def test_run_suite_reports_everything(tmp_path):
    cfg = bench.BenchConfig(tasks=bench.select_tasks("003,008,019"), model_kind="oracle", repeat=2, jobs=3,
                            local=True, out=tmp_path)
    res = bench.run_suite(cfg)
    s = res["summary"]
    assert s["overall"]["runs"] == 6 and s["overall"]["passed"] == 6 and s["errors"] == 0
    assert set(s["by_category"]) == {"sql", "logs"} and s["by_task"]["008-log-triage"]["runs"] == 2
    assert s["cost"]["total_usd"] == 0 and s["tokens"]["input_tokens"] > 0
    assert s["speedup"]["jobs"] > 1 and s["time"]["sum_run_s"] >= s["time"]["suite_wall_s"]
    assert s["tool_calls"] == 2 * (1 + 4 + 3)       # 003: 1 query, 008: 3 bash + write, 019: 3 queries
    out = Path(res["dir"])
    saved = json.loads((out / "results.json").read_text())
    assert len(saved["rows"]) == 6 and all(Path(r["trajectory"]).exists() for r in saved["rows"])
    report = (out / "report.md").read_text()
    assert "Success rate | **100.0%** (6/6)" in report and "| 019-sql-three-questions | sql | 2/2 |" in report


def test_jobs_run_tasks_at_the_same_time(tmp_path):
    cfg = bench.BenchConfig(tasks=bench.select_tasks("003,006,010,012"), model_kind="oracle", jobs=4,
                            local=True, oracle_latency=0.2, out=tmp_path)
    s = bench.run_suite(cfg)["summary"]
    # 4 tasks x 2 model calls x 0.2 s = 1.6 s one at a time; together about 0.4 s
    assert s["time"]["suite_wall_s"] < 1.0 and s["speedup"]["jobs"] > 2.5


def test_a_broken_run_is_a_failed_row_not_a_crash(tmp_path):
    task = load_task(ROOT / "tasks" / "003-sql-revenue")
    task.path = tmp_path            # no solution.json here
    cfg = bench.BenchConfig(tasks=[task], model_kind="oracle", local=True, out=tmp_path)
    res = bench.run_suite(cfg)
    row = res["rows"][0]
    assert not row["passed"] and "no solution.json" in row["error"] and res["summary"]["errors"] == 1
    assert "## Errors" in (Path(res["dir"]) / "report.md").read_text()


def test_cli_min_success_and_local_guard(tmp_path, capsys):
    assert bench.main(["--tasks", "003", "--model-kind", "null", "--local", "--out", str(tmp_path),
                       "--min-success", "0.5"]) == 1
    assert bench.main(["--tasks", "003", "--model-kind", "oracle", "--local", "--out", str(tmp_path),
                       "--min-success", "1.0"]) == 0
    with pytest.raises(SystemExit):
        bench.main(["--local"])                      # a real model never runs unsandboxed
    assert "success 1/1" in capsys.readouterr().out
