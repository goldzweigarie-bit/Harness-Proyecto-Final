"""Milestone 7: the benchmark. Runs the task suite and reports success rate, cost, time and speedup.

    python3 -m harness.bench                                   # every task, real model (needs a key + Docker)
    python3 -m harness.bench --model-kind oracle --local       # reference solutions: no key, no Docker
    python3 -m harness.bench --model-kind null --local         # an agent that does nothing: all must fail
    python3 -m harness.bench --tasks 003,010,019 --repeat 3 --jobs 4
    python3 -m harness.bench --compare-jobs 1,4 --model-kind oracle --oracle-latency 0.3 --local

What it measures
----------------
  success   share of runs whose checks all passed, with a 95% Wilson interval (honest for small n),
            per task, per category and overall
  cost      USD from each run's token usage and data/pricing.json (pricing.py)
  time      wall time per run (mean, median, p95) and of the whole suite
  speedup   three kinds, all from measured times:
              jobs     sum of the runs' wall times / suite wall time: what running tasks at the same
                       time (--jobs) saved
              tools    sum of tool-call times / wall time of the tool calls: what concurrent tool calls
                       inside a turn saved (Milestone 6)
              compare  --compare-jobs runs the suite once per value and divides the times

Each run is a normal harness run (run.run_task): its own sandbox, session and trajectory, under
<out>/<stamp>/runs/. Tasks run concurrently with asyncio.gather + a Semaphore(jobs), each in a
worker thread, like the sub-agents of Milestone 6. Results go to results.json and report.md.

Model kinds
-----------
  api     the provider and model given (--provider, --model), as in harness.run
  oracle  replays tasks/<id>/solution.json: proves every task can pass and the harness works
  null    answers "I don't know" at once: proves every check can fail
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .audit import AuditLog
from .concurrency import MODES, ConcurrencyConfig
from .models import NullModel, OracleModel, get_model
from .pricing import cost_usd
from .run import run_task
from .sandbox import DockerSandbox, LocalSandbox, SandboxLimits
from .tasks import load_task

TASKS_DIR = Path(__file__).resolve().parents[1] / "tasks"
MODEL_KINDS = ("api", "oracle", "null")


@dataclass
class BenchConfig:
    tasks: list = field(default_factory=list)       # Task objects
    model_kind: str = "api"
    provider: str = "anthropic"
    model: str | None = None
    repeat: int = 1
    jobs: int = 1
    local: bool = False
    image: str = "nerv-sandbox:latest"
    limits: SandboxLimits = field(default_factory=SandboxLimits)
    concurrency: ConcurrencyConfig = field(default_factory=ConcurrencyConfig)
    oracle_latency: float = 0.0
    cmd_timeout: int = 60
    cache: bool = True
    out: Path = Path("runs/bench")


def select_tasks(spec: str | None, tasks_dir: Path = TASKS_DIR) -> list:
    """All tasks, or those whose id starts with one of the comma-separated prefixes ("003,01")."""
    every = [load_task(d) for d in sorted(tasks_dir.iterdir()) if (d / "task.json").exists()]
    if not spec:
        return every
    wanted = [s.strip() for s in spec.split(",") if s.strip()]
    chosen = [t for t in every if any(t.id.startswith(w) for w in wanted)]
    if not chosen:
        raise ValueError(f"no task matches {spec!r}")
    return chosen


def make_model(cfg: BenchConfig, task):
    if cfg.model_kind == "oracle":
        if not task.solution:
            raise ValueError(f"task {task.id} has no solution.json")
        return OracleModel(task.solution, latency=cfg.oracle_latency)
    if cfg.model_kind == "null":
        return NullModel()
    return get_model(cfg.provider, cfg.model, cache=cfg.cache)


def run_one(cfg: BenchConfig, task, rep: int, runs_dir: Path, audit, enterprise_data) -> dict:
    """One task, one repetition. Never raises: a failure becomes a failed row with `error`."""
    row = {"task": task.id, "category": task.category, "rep": rep, "passed": False, "exit_status": "error",
           "steps": 0, "wall_s": 0.0, "usage": {}, "cost_usd": None, "tool_calls": 0, "tools_s": 0.0,
           "tools_sum_s": 0.0, "subagents": 0, "failed_checks": [], "error": None, "trajectory": None}
    t0 = time.monotonic()
    try:
        model = make_model(cfg, task)
        row["model"] = getattr(model, "name", "?")
        sandbox = LocalSandbox() if cfg.local else DockerSandbox(image=cfg.image, limits=cfg.limits)
        with sandbox:
            traj = run_task(task, model, sandbox, runs_dir, cmd_timeout=cfg.cmd_timeout,
                            enterprise_data=enterprise_data, user="bench", audit=audit,
                            concurrency=cfg.concurrency)
        events = traj.get("events", [])
        row.update(
            passed=traj["check"]["passed"], exit_status=traj["exit_status"], steps=traj["steps"],
            usage=traj["usage"], error=traj.get("error"), trajectory=traj.get("path"),
            cost_usd=cost_usd(row["model"], traj["usage"]),
            tool_calls=sum(len(e.get("calls", [])) for e in events),
            tools_s=round(sum(e.get("tools_s", 0) for e in events), 3),
            tools_sum_s=round(sum(e.get("tools_sum_s", 0) for e in events), 3),
            subagents=sum(len(b["agents"]) for b in traj.get("subagents") or []),
            failed_checks=[r["type"] for r in traj["check"]["results"] if not r["passed"]],
        )
    except Exception as e:  # sandbox would not start, setup failed, bad task...
        row["error"] = f"{type(e).__name__}: {e}"
    row["wall_s"] = round(time.monotonic() - t0, 3)
    return row


def run_suite(cfg: BenchConfig, label: str | None = None) -> dict:
    """Run every task cfg.repeat times, at most cfg.jobs at once. Returns rows + summary."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(cfg.out) / (f"{stamp}_{label}" if label else stamp)
    runs_dir = out_dir / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    audit = AuditLog(runs_dir / "audit.jsonl")
    enterprise_data = None
    if any({"sql_query", "search_docs"} & set(t.tools) for t in cfg.tasks):
        from .enterprise import EnterpriseData
        enterprise_data = EnterpriseData()          # loaded once, shared read-only by every run

    work = [(t, rep) for rep in range(1, cfg.repeat + 1) for t in cfg.tasks]

    async def main():
        sem = asyncio.Semaphore(max(1, cfg.jobs))

        async def one(task, rep):
            async with sem:
                return await asyncio.to_thread(run_one, cfg, task, rep, runs_dir, audit, enterprise_data)

        return await asyncio.gather(*(one(t, r) for t, r in work))

    t0 = time.monotonic()
    rows = asyncio.run(main())
    suite_wall = time.monotonic() - t0
    result = {"started_at": stamp, "label": label, "config": describe(cfg), "rows": rows,
              "summary": summarize(rows, suite_wall), "dir": str(out_dir)}
    (out_dir / "results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    (out_dir / "report.md").write_text(render_markdown(result))
    return result


def describe(cfg: BenchConfig) -> dict:
    d = {k: v for k, v in asdict(cfg).items() if k not in ("tasks", "out")}
    d["tasks"] = [t.id for t in cfg.tasks]
    return d


# ------------------------------------------------------------------ statistics

def wilson(passed: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% confidence interval for a success rate. Unlike p ± 1.96·sqrt(p(1-p)/n) it stays inside
    [0, 1] and is not absurdly narrow when n is small or p is 0 or 1."""
    if n == 0:
        return 0.0, 0.0
    p = passed / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def percentile(xs: list[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100)."""
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[max(0, math.ceil(q / 100 * len(s)) - 1)]


def _group(rows: list[dict]) -> dict:
    n = len(rows)
    k = sum(r["passed"] for r in rows)
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    return {"runs": n, "passed": k, "success_rate": round(k / n, 4) if n else 0.0, "ci95": wilson(k, n),
            "mean_wall_s": round(statistics.mean(r["wall_s"] for r in rows), 3) if n else 0.0,
            "mean_steps": round(statistics.mean(r["steps"] for r in rows), 2) if n else 0.0,
            "cost_usd": round(sum(costs), 6) if costs else None}


def summarize(rows: list[dict], suite_wall: float) -> dict:
    walls = [r["wall_s"] for r in rows]
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    passed = sum(r["passed"] for r in rows)
    tokens = {}
    for r in rows:
        for key, v in (r.get("usage") or {}).items():
            tokens[key] = tokens.get(key, 0) + v
    tools_s = sum(r["tools_s"] for r in rows)
    tools_sum = sum(r["tools_sum_s"] for r in rows)
    by = lambda key: {v: _group([r for r in rows if r[key] == v]) for v in sorted({r[key] for r in rows})}
    return {
        "overall": _group(rows),
        "by_category": by("category"),
        "by_task": by("task"),
        "errors": sum(1 for r in rows if r["error"]),
        "tokens": tokens,
        "cost": {"total_usd": round(sum(costs), 6) if costs else None,
                 "per_run_usd": round(sum(costs) / len(costs), 6) if costs else None,
                 "per_pass_usd": round(sum(costs) / passed, 6) if costs and passed else None,
                 "priced_runs": len(costs)},
        "time": {"suite_wall_s": round(suite_wall, 3), "sum_run_s": round(sum(walls), 3),
                 "mean_s": round(statistics.mean(walls), 3) if walls else 0.0,
                 "median_s": round(statistics.median(walls), 3) if walls else 0.0,
                 "p95_s": percentile(walls, 95)},
        "speedup": {"jobs": round(sum(walls) / suite_wall, 2) if suite_wall else None,
                    "tools": round(tools_sum / tools_s, 2) if tools_s else None},
        "tool_calls": sum(r["tool_calls"] for r in rows),
        "subagents": sum(r["subagents"] for r in rows),
    }


# ------------------------------------------------------------------ reports

def _pct(x) -> str:
    return f"{100 * x:.1f}%"


def _usd(x) -> str:
    return "n/a" if x is None else f"${x:.4f}"


def render_markdown(result: dict) -> str:
    s, c = result["summary"], result["config"]
    o = s["overall"]
    lines = [f"# NERV benchmark — {result['started_at']}", "",
             f"Model: `{c['model_kind']}`" + (f" ({c['provider']} {c['model'] or 'default'})" if c["model_kind"] == "api" else "")
             + f" · tasks: {len(c['tasks'])} · repeat: {c['repeat']} · jobs: {c['jobs']} · "
             f"tool calls: `--parallel {c['concurrency']['parallel']}` · sandbox: {'local' if c['local'] else 'docker'}", "",
             "## Summary", "",
             "| Metric | Value |", "|---|---|",
             f"| Success rate | **{_pct(o['success_rate'])}** ({o['passed']}/{o['runs']}), 95% CI {_pct(o['ci95'][0])}–{_pct(o['ci95'][1])} |",
             f"| Total cost | {_usd(s['cost']['total_usd'])} (per run {_usd(s['cost']['per_run_usd'])}, per passed run {_usd(s['cost']['per_pass_usd'])}) |",
             f"| Tokens | {s['tokens'].get('input_tokens', 0):,} in / {s['tokens'].get('output_tokens', 0):,} out / "
             f"{s['tokens'].get('cache_read_input_tokens', 0):,} cache read |",
             f"| Suite wall time | {s['time']['suite_wall_s']} s (sum of runs {s['time']['sum_run_s']} s) |",
             f"| Run time | mean {s['time']['mean_s']} s · median {s['time']['median_s']} s · p95 {s['time']['p95_s']} s |",
             f"| Speedup from --jobs | {s['speedup']['jobs']}× |",
             f"| Speedup from concurrent tool calls | " + (f"{s['speedup']['tools']}×" if s['speedup']['tools'] else "n/a")
             + f" over {s['tool_calls']} calls |",
             f"| Sub-agents started | {s['subagents']} |",
             f"| Runs with harness errors | {s['errors']} |", "",
             "## By category", "", "| Category | Success | 95% CI | Mean time | Cost |", "|---|---|---|---|---|"]
    for k, g in s["by_category"].items():
        lines.append(f"| {k} | {g['passed']}/{g['runs']} ({_pct(g['success_rate'])}) | {_pct(g['ci95'][0])}–{_pct(g['ci95'][1])} "
                     f"| {g['mean_wall_s']} s | {_usd(g['cost_usd'])} |")
    lines += ["", "## By task", "", "| Task | Category | Passed | Steps | Mean time | Cost | Failed checks |",
              "|---|---|---|---|---|---|---|"]
    for tid, g in s["by_task"].items():
        rows = [r for r in result["rows"] if r["task"] == tid]
        failed = sorted({f for r in rows for f in r["failed_checks"]} | ({"error"} if any(r["error"] for r in rows) else set()))
        lines.append(f"| {tid} | {rows[0]['category']} | {g['passed']}/{g['runs']} | {g['mean_steps']} | {g['mean_wall_s']} s "
                     f"| {_usd(g['cost_usd'])} | {', '.join(failed) or '—'} |")
    errs = [r for r in result["rows"] if r["error"]]
    if errs:
        lines += ["", "## Errors", ""] + [f"- `{r['task']}` (rep {r['rep']}): {r['error']}" for r in errs]
    return "\n".join(lines) + "\n"


def print_summary(result: dict) -> None:
    s = result["summary"]
    o = s["overall"]
    print(f"\n{'task':<26}{'cat':<9}{'pass':>6}{'steps':>7}{'time':>9}{'cost':>11}  failed")
    for tid, g in s["by_task"].items():
        rows = [r for r in result["rows"] if r["task"] == tid]
        failed = ",".join(sorted({f for r in rows for f in r["failed_checks"]})) or ("error" if any(r["error"] for r in rows) else "")
        print(f"{tid:<26}{rows[0]['category']:<9}{g['passed']:>3}/{g['runs']:<2}{g['mean_steps']:>7}"
              f"{g['mean_wall_s']:>8.2f}s{_usd(g['cost_usd']):>11}  {failed}")
    print(f"\nsuccess {o['passed']}/{o['runs']} = {_pct(o['success_rate'])} (95% CI {_pct(o['ci95'][0])}–{_pct(o['ci95'][1])})"
          f" · cost {_usd(s['cost']['total_usd'])} · suite {s['time']['suite_wall_s']}s"
          f" · speedup jobs {s['speedup']['jobs']}x, tools " + (f"{s['speedup']['tools']}x" if s['speedup']['tools'] else "n/a"))
    for r in result["rows"]:
        if r["error"]:
            print(f"  error in {r['task']} (rep {r['rep']}): {r['error'][:200]}")
    print(f"report: {result['dir']}/report.md")


def compare_jobs(cfg: BenchConfig, values: list[int]) -> list[dict]:
    """Run the same suite once per --jobs value; speedup is relative to the first value."""
    out = []
    for j in values:
        cfg.jobs = j
        res = run_suite(cfg, label=f"jobs{j}")
        out.append({"jobs": j, "wall_s": res["summary"]["time"]["suite_wall_s"],
                    "success_rate": res["summary"]["overall"]["success_rate"], "dir": res["dir"]})
    base = out[0]["wall_s"]
    for row in out:
        row["speedup"] = round(base / row["wall_s"], 2) if row["wall_s"] else None
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the NERV task suite and report success, cost, time and speedup")
    ap.add_argument("--tasks", help="comma-separated id prefixes, e.g. 003,01 (default: all)")
    ap.add_argument("--model-kind", choices=MODEL_KINDS, default="api",
                    help="api = real model (default); oracle = reference solutions; null = does nothing")
    ap.add_argument("--provider", default="anthropic", choices=["anthropic", "openai", "ollama", "nvidia"])
    ap.add_argument("--model", default=None)
    ap.add_argument("--repeat", type=int, default=1, help="runs per task")
    ap.add_argument("--jobs", type=int, default=1, help="tasks running at the same time")
    ap.add_argument("--compare-jobs", help="run the suite once per value, e.g. 1,4, and report the speedup")
    ap.add_argument("--local", action="store_true", help="run on the host instead of Docker (unsafe; oracle/null only)")
    ap.add_argument("--image", default="nerv-sandbox:latest")
    ap.add_argument("--timeout", type=int, default=60, help="per-command timeout in seconds")
    ap.add_argument("--parallel", choices=MODES, default="safe", help="tool calls of one turn (Milestone 6)")
    ap.add_argument("--max-subagents", type=int, default=3)
    ap.add_argument("--oracle-latency", type=float, default=0.0, help="oracle: seconds of fake API time per call")
    ap.add_argument("--no-cache", action="store_true", help="disable Anthropic prompt caching")
    ap.add_argument("--min-success", type=float, help="exit 1 if the success rate is below this (0..1), for CI")
    ap.add_argument("--out", default="runs/bench")
    args = ap.parse_args(argv)
    if args.local and args.model_kind == "api":
        ap.error("--local runs commands on your machine without isolation; use it only with --model-kind oracle/null")

    cfg = BenchConfig(tasks=select_tasks(args.tasks), model_kind=args.model_kind, provider=args.provider,
                      model=args.model, repeat=args.repeat, jobs=args.jobs, local=args.local, image=args.image,
                      concurrency=ConcurrencyConfig(parallel=args.parallel, max_subagents=args.max_subagents),
                      oracle_latency=args.oracle_latency, cmd_timeout=args.timeout, cache=not args.no_cache,
                      out=Path(args.out))
    if args.compare_jobs:
        values = [int(v) for v in args.compare_jobs.split(",")]
        table = compare_jobs(cfg, values)
        print(f"\n{'jobs':>5}{'suite time':>12}{'speedup':>9}{'success':>9}")
        for r in table:
            print(f"{r['jobs']:>5}{r['wall_s']:>11.2f}s{r['speedup']:>8.2f}x{_pct(r['success_rate']):>9}")
        return 0
    result = run_suite(cfg)
    print_summary(result)
    if args.min_success is not None and result["summary"]["overall"]["success_rate"] < args.min_success:
        print(f"success rate below --min-success {args.min_success}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
