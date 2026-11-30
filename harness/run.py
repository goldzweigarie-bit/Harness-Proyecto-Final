"""Run one task end to end and save its trajectory.

    python -m harness.run tasks/001-fizzbuzz                       # native tool calling (default)
    python -m harness.run tasks/001-fizzbuzz --protocol text       # Milestone 1 text protocol
    python -m harness.run tasks/001-fizzbuzz --provider openai --model gpt-4.1-mini
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .agent import run_agent, run_agent_tools
from .checks import evaluate
from .models import get_model
from .sandbox import DockerSandbox, LocalSandbox, SandboxLimits
from .tasks import load_task
from .tools import GENERAL_TOOLS, ToolContext

ENTERPRISE = {"sql_query", "search_docs"}


def build_tools(task, enterprise_data=None) -> dict:
    """The tool set a task asks for. Enterprise tools need an identity and the enterprise data."""
    tools = {}
    unknown = set(task.tools) - set(GENERAL_TOOLS) - ENTERPRISE
    if unknown:
        raise ValueError(f"task {task.id}: unknown tools {sorted(unknown)}")
    for name in task.tools:
        if name in GENERAL_TOOLS:
            tools[name] = GENERAL_TOOLS[name]
    if ENTERPRISE & set(task.tools):
        if not task.identity:
            raise ValueError(f"task {task.id}: enterprise tools need an `identity`")
        from .enterprise import EnterpriseData, enterprise_tools
        data = enterprise_data or EnterpriseData()
        tools.update({k: v for k, v in enterprise_tools(data, task.identity).items() if k in task.tools})
    return tools


def run_task(task, model, sandbox, runs_dir: Path = Path("runs"), cmd_timeout: int = 60,
             protocol: str = "tools", enterprise_data=None) -> dict:
    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    if task.files_dir:
        sandbox.copy_in(str(task.files_dir))
    ctx = ToolContext(sandbox=sandbox, identity=task.identity, cmd_timeout=cmd_timeout)
    if protocol == "tools":
        tools = build_tools(task, enterprise_data)
        res = run_agent_tools(model, tools, ctx, task.instruction, max_steps=task.max_steps)
    elif protocol == "text":
        if ENTERPRISE & set(task.tools):
            raise ValueError(f"task {task.id} needs enterprise tools, which only the tools protocol offers")
        tools = {"bash": None}
        res = run_agent(model, sandbox, task.instruction, max_steps=task.max_steps, cmd_timeout=cmd_timeout)
    else:
        raise ValueError(f"unknown protocol {protocol!r}")
    passed, results = evaluate(task.checks, sandbox, res.final_answer, res.messages, ctx.denials, timeout=cmd_timeout)
    traj = {
        "task_id": task.id,
        "model": getattr(model, "name", "?"),
        "protocol": protocol,
        "identity": task.identity,
        "tools": list(tools),
        "sandbox": type(sandbox).__name__,
        "limits": asdict(sandbox.limits) if hasattr(sandbox, "limits") else None,
        "started_at": started.isoformat(),
        "wall_s": round(time.monotonic() - t0, 3),
        "exit_status": res.exit_status,
        "error": res.error,
        "steps": res.steps,
        "usage": res.usage,
        "final_answer": res.final_answer,
        "check": {"passed": passed, "results": results},
        "denials": ctx.denials,
        "events": res.events,
        "messages": res.messages,
    }
    # a random suffix keeps two runs started in the same second (e.g. in parallel) from overwriting each other
    out_dir = runs_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}_{task.id}_{uuid.uuid4().hex[:6]}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "trajectory.json").write_text(json.dumps(traj, indent=2, ensure_ascii=False))
    traj["path"] = str(out_dir / "trajectory.json")
    return traj


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run one task with the NERV harness")
    ap.add_argument("task", help="path to a task directory, e.g. tasks/001-fizzbuzz")
    ap.add_argument("--provider", default="anthropic", choices=["anthropic", "openai", "ollama"])
    ap.add_argument("--model", default=None)
    ap.add_argument("--protocol", default="tools", choices=["tools", "text"],
                    help="tools = native tool calling (default); text = Milestone 1 regex protocol")
    ap.add_argument("--image", default="nerv-sandbox:latest")
    ap.add_argument("--local", action="store_true", help="run on the host instead of Docker (unsafe, debugging only)")
    ap.add_argument("--timeout", type=int, default=60, help="per-command timeout in seconds")
    ap.add_argument("--cpus", type=float, default=1.0)
    ap.add_argument("--memory", default="512m")
    ap.add_argument("--pids", type=int, default=256)
    ap.add_argument("--network", default="none", help='"none" (default) or "bridge" to allow network')
    args = ap.parse_args(argv)

    task = load_task(args.task)
    model = get_model(args.provider, args.model)
    limits = SandboxLimits(network=args.network, cpus=args.cpus, memory=args.memory, pids=args.pids)
    sandbox = LocalSandbox() if args.local else DockerSandbox(image=args.image, limits=limits)
    with sandbox:
        traj = run_task(task, model, sandbox, cmd_timeout=args.timeout, protocol=args.protocol)
    u = traj["usage"]
    print(f"{task.id}: {traj['exit_status']} in {traj['steps']} steps, {traj['wall_s']}s, "
          f"{u['input_tokens']} in / {u['output_tokens']} out tokens, "
          f"check {'PASSED' if traj['check']['passed'] else 'FAILED'}")
    for r in traj["check"]["results"]:
        if not r["passed"]:
            detail = {k: v for k, v in r.items() if k not in ("type", "passed", "output", "cmd")}
            print(f"  failed: {r['type']} {detail}")
    if traj["denials"]:
        print(f"  permission refusals: {len(traj['denials'])}")
    if traj["final_answer"]:
        print(f"answer: {traj['final_answer'][:500]}")
    print(f"trajectory: {traj['path']}")
    return 0 if traj["check"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
