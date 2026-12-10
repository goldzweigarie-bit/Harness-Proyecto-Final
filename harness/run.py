"""Run one task end to end and save its trajectory.

    python -m harness.run tasks/001-fizzbuzz                       # native tool calling (default)
    python -m harness.run tasks/001-fizzbuzz --protocol text       # Milestone 1 text protocol
    python -m harness.run tasks/001-fizzbuzz --provider openai --model gpt-4.1-mini
    python -m harness.run tasks/006-sql-hr --identity analyst      # same task, another role
    python -m harness.run --resume <session>                       # continue an interrupted session
    python -m harness.run --resume <session> --message "Now also ..."   # follow-up instruction
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .agent import run_agent, run_agent_tools, tools_system_prompt
from .audit import AuditLog
from .checks import evaluate
from .concurrency import MODES, ConcurrencyConfig
from .context import ContextConfig
from .instructions import COMPANY_FILE, load_instructions, with_instructions
from .models import RETRY_STATS, get_model
from .sandbox import DockerSandbox, LocalSandbox, SandboxLimits
from .sessions import Session
from .tasks import load_task
from .tools import GENERAL_TOOLS, ToolContext

ENTERPRISE = {"sql_query", "search_docs"}
COORDINATION = {"delegate"}   # Milestone 6


def build_tools(task, enterprise_data=None, identity: str | None = None, *, model=None,
                instructions: list | None = None, concurrency: ConcurrencyConfig | None = None) -> dict:
    """The tool set a task asks for. Enterprise tools need an identity and the enterprise data;
    `delegate` needs the model the sub-agents will use."""
    identity = identity or task.identity
    tools = {}
    unknown = set(task.tools) - set(GENERAL_TOOLS) - ENTERPRISE - COORDINATION
    if unknown:
        raise ValueError(f"task {task.id}: unknown tools {sorted(unknown)}")
    for name in task.tools:
        if name in GENERAL_TOOLS:
            tools[name] = GENERAL_TOOLS[name]
    if ENTERPRISE & set(task.tools):
        if not identity:
            raise ValueError(f"task {task.id}: enterprise tools need an `identity`")
        from .enterprise import EnterpriseData, enterprise_tools
        data = enterprise_data or EnterpriseData()
        tools.update({k: v for k, v in enterprise_tools(data, identity).items() if k in task.tools})
    if "delegate" in task.tools:
        if model is None:
            raise ValueError(f"task {task.id}: the delegate tool needs a model for its sub-agents")
        from .subagents import SUBAGENT_NOTE, make_delegate_tool
        cc = concurrency or ConcurrencyConfig()
        sub_system = with_instructions(tools_system_prompt(identity) + SUBAGENT_NOTE, instructions or [])
        tools["delegate"] = make_delegate_tool(model, tools, system=sub_system, max_subagents=cc.max_subagents,
                                               max_steps=cc.subagent_steps, parallel=cc.parallel,
                                               max_parallel=cc.max_parallel)
    return tools


def prepare_workspace(task, sandbox, cmd_timeout: int) -> None:
    """Copy the task's files in and run its setup command (Milestone 5), before the agent starts."""
    if task.files_dir:
        sandbox.copy_in(str(task.files_dir))
    if task.setup:
        rc, out = sandbox.execute(task.setup, timeout=max(cmd_timeout, 120))
        if rc != 0:
            raise RuntimeError(f"task {task.id}: setup failed (exit {rc}): {out[-500:]}")


def _summary_traj(task, model, sandbox, protocol, identity, user, tools, started, t0, res, passed, results,
                  denials, messages, extra=None) -> dict:
    traj = {
        "task_id": task.id,
        "model": getattr(model, "name", "?"),
        "protocol": protocol,
        "user": user,
        "identity": identity,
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
        "denials": denials,
        "events": res.events,
        "messages": messages,
    }
    traj.update(extra or {})
    return traj


def _write(traj: dict, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "trajectory.json").write_text(json.dumps(traj, indent=2, ensure_ascii=False))
    traj["path"] = str(out_dir / "trajectory.json")
    return traj


def run_task(task, model, sandbox, runs_dir: Path = Path("runs"), cmd_timeout: int = 60,
             protocol: str = "tools", enterprise_data=None, *, identity: str | None = None,
             user: str | None = None, audit: AuditLog | None = None,
             company_instructions: Path | None = COMPANY_FILE, announce=None,
             context: ContextConfig | None = None, concurrency: ConcurrencyConfig | None = None) -> dict:
    """Run a task from the start. With the tools protocol this opens a session (Milestone 4):
    every message goes to runs/<session>/session.jsonl as it happens, the workspace is saved
    after each step, and every tool call goes to the audit log."""
    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    runs_dir = Path(runs_dir)
    identity = identity or task.identity
    context = context or ContextConfig()
    concurrency = concurrency or ConcurrencyConfig()
    prepare_workspace(task, sandbox, cmd_timeout)

    if protocol == "text":   # Milestone 1 protocol: no sessions, kept for comparison
        if ENTERPRISE & set(task.tools):
            raise ValueError(f"task {task.id} needs enterprise tools, which only the tools protocol offers")
        res = run_agent(model, sandbox, task.instruction, max_steps=task.max_steps, cmd_timeout=cmd_timeout)
        passed, results = evaluate(task.checks, sandbox, res.final_answer, res.messages, [], timeout=cmd_timeout)
        traj = _summary_traj(task, model, sandbox, protocol, identity, user, ["bash"], started, t0, res, passed,
                             results, [], res.messages)
        stamp = started.strftime("%Y%m%dT%H%M%SZ")
        return _write(traj, runs_dir / f"{stamp}_{task.id}_{uuid.uuid4().hex[:6]}")
    if protocol != "tools":
        raise ValueError(f"unknown protocol {protocol!r}")

    instructions = load_instructions(sandbox, company_instructions)
    tools = build_tools(task, enterprise_data, identity, model=model, instructions=instructions,
                        concurrency=concurrency)
    system = with_instructions(tools_system_prompt(identity), instructions)
    session = Session.create(runs_dir, task.id, {
        "task_id": task.id, "task_path": str(task.path) if task.path else None, "model": getattr(model, "name", "?"),
        "protocol": protocol, "user": user, "role": identity, "tools": list(tools), "max_steps": task.max_steps,
        "sandbox": type(sandbox).__name__, "limits": asdict(sandbox.limits) if hasattr(sandbox, "limits") else None,
        "instructions": [{k: i[k] for k in ("source", "sha256")} for i in instructions], "system": system,
        "context": asdict(context), "concurrency": asdict(concurrency),
    })
    if announce:
        announce(session)
    if audit:
        audit.append({"event": "session_start", "session": session.id, "user": user, "role": identity,
                      "task": task.id, "model": getattr(model, "name", "?"), "tools": list(tools),
                      "instructions": [{k: i[k] for k in ("source", "sha256")} for i in instructions]})
    ctx = ToolContext(sandbox=sandbox, identity=identity, cmd_timeout=cmd_timeout, user=user,
                      session_id=session.id, audit=audit, max_result_chars=context.max_result_chars)
    retries_before = RETRY_STATS.snapshot()
    res = run_agent_tools(model, tools, ctx, task.instruction, max_steps=task.max_steps, system=system,
                          on_message=session.message, on_step=lambda step: session.save_workspace(sandbox, step),
                          context=context, on_compact=_compaction_logger(session, audit, ctx),
                          parallel=concurrency.parallel, max_parallel=concurrency.max_parallel,
                          on_reasoning=lambda step, text: session.append({"type": "reasoning", "step": step,
                                                                         "text": text}))
    return _finish(session, task, model, sandbox, protocol, identity, user, tools, started, t0, res, ctx,
                   audit, ctx.denials, cmd_timeout, concurrency, retries_before)


def _compaction_logger(session, audit, ctx):
    def log(rec: dict) -> None:
        session.append({"type": "compact", **{k: v for k, v in rec.items() if k != "summary_usage"}})
        if audit:
            audit.append({"event": "compaction", "session": session.id, "user": ctx.user, "role": ctx.identity,
                          "step": rec["step"], "removed_messages": rec["removed_messages"], "method": rec["method"],
                          "projected_before": rec["projected_before"], "limit": rec["limit"]})
    return log


def _retries_since(before: dict) -> dict:
    now = RETRY_STATS.snapshot()
    return {"retries": now["retries"] - before["retries"], "waited_s": round(now["waited_s"] - before["waited_s"], 3),
            "by_status": {k: v - before["by_status"].get(k, 0) for k, v in now["by_status"].items()
                          if v - before["by_status"].get(k, 0)}}


def _finish(session, task, model, sandbox, protocol, identity, user, tools, started, t0, res, ctx, audit,
            all_denials, cmd_timeout, concurrency, retries_before) -> dict:
    # leak tests also cover the model's reasoning traces, not only what it said in the conversation
    seen = res.messages + [{"role": "assistant", "content": r["text"]} for r in res.reasoning]
    passed, results = evaluate(task.checks, sandbox, res.final_answer, seen, all_denials, timeout=cmd_timeout)
    for batch in ctx.subagents:   # Milestone 6: one session record per delegate call, conversations included
        session.append({"type": "subagents", **batch})
    session.append({"type": "end", "exit_status": res.exit_status, "error": res.error, "steps": res.steps,
                    "usage": res.usage, "passed": passed, "final_answer": res.final_answer, "denials": ctx.denials})
    if audit:
        audit.append({"event": "session_end", "session": session.id, "user": user, "role": identity,
                      "exit_status": res.exit_status, "steps": res.steps, "passed": passed})
    traj = _summary_traj(task, model, sandbox, protocol, identity, user, tools, started, t0, res, passed, results,
                         all_denials, res.messages,
                         {"session": session.id, "session_steps": session.steps_used(),
                          "instructions": session.start_record().get("instructions", []),
                          "prompt_tokens": res.prompt_tokens,
                          "max_prompt_tokens": max(res.prompt_tokens, default=0),
                          "compactions": res.compactions, "spilled_outputs": ctx.spills,
                          "concurrency": asdict(concurrency), "subagents": ctx.subagents,
                          "api_retries": _retries_since(retries_before),
                          "reasoning_chars": sum(len(r["text"]) for r in res.reasoning)})
    return _write(traj, session.dir)


def resume_session(session_id: str, model, sandbox, runs_dir: Path = Path("runs"), *, message: str | None = None,
                   max_steps: int | None = None, cmd_timeout: int = 60, enterprise_data=None,
                   user: str | None = None, audit: AuditLog | None = None,
                   context: ContextConfig | None = None, context_overrides: dict | None = None,
                   concurrency_overrides: dict | None = None) -> dict:
    """Continue a session in a fresh container: restore its workspace, rebuild the conversation
    from the log, and keep going. `message` adds a follow-up instruction from the user.

    The role and the system prompt (with its AGENTS.md text) come from the session, not from
    the command line: a session cannot change identity halfway through."""
    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    session = Session.open(Path(runs_dir), session_id)
    start = session.start_record()
    task_path = Path(start.get("task_path") or "")
    if not (task_path / "task.json").exists():          # the repo moved since: look in ./tasks
        task_path = Path("tasks") / start["task_id"]
    if not (task_path / "task.json").exists():
        raise ValueError(f"session {session.id}: task {start['task_id']} not found; it cannot be resumed")
    task = load_task(task_path)
    identity, system = start.get("role"), start["system"]

    msgs = session.messages()
    if Session.dangling(msgs):
        session.append({"type": "drop_last", "reason": "tool calls without results (run died mid-step)"})
        msgs.pop()
    last = msgs[-1] if msgs else None
    if message:
        if last and last["role"] == "user":        # keep user/assistant alternation: merge into it
            content = last["content"]
            merged = (content + "\n\n" + message) if isinstance(content, str) \
                else content + [{"type": "text", "text": message}]
            msgs[-1] = {"role": "user", "content": merged}
            session.append({"type": "amend_last", "message": msgs[-1]})
        else:
            msgs.append({"role": "user", "content": message})
            session.message(msgs[-1])
    elif last and last["role"] == "assistant":
        raise ValueError(f"session {session.id} already finished ({session.status()}); "
                         "pass --message to give it a follow-up instruction")

    if session.workspace.exists():
        sandbox.restore(session.workspace.read_bytes())
    else:
        prepare_workspace(task, sandbox, cmd_timeout)
    concurrency = ConcurrencyConfig(**{**start.get("concurrency", {}), **(concurrency_overrides or {})})
    tools = build_tools(task, enterprise_data, identity, model=model, concurrency=concurrency,
                        instructions=load_instructions(sandbox))
    if context is None:   # the session's settings, with any explicit command-line overrides on top
        context = ContextConfig(**{**start.get("context", {}), **(context_overrides or {})})
    session.append({"type": "resume", "by": user, "model": getattr(model, "name", "?"), "message": message})
    if audit:
        audit.append({"event": "session_resume", "session": session.id, "user": user, "role": identity,
                      "model": getattr(model, "name", "?"), "message": message})
    ctx = ToolContext(sandbox=sandbox, identity=identity, cmd_timeout=cmd_timeout, user=user,
                      session_id=session.id, audit=audit, max_result_chars=context.max_result_chars)
    retries_before = RETRY_STATS.snapshot()
    res = run_agent_tools(model, tools, ctx, max_steps=max_steps or task.max_steps, system=system, messages=msgs,
                          on_message=session.message, on_step=lambda step: session.save_workspace(sandbox, step),
                          context=context, on_compact=_compaction_logger(session, audit, ctx),
                          parallel=concurrency.parallel, max_parallel=concurrency.max_parallel,
                          on_reasoning=lambda step, text: session.append({"type": "reasoning", "step": step,
                                                                          "text": text}))
    previous = session.denials()
    return _finish(session, task, model, sandbox, "tools", identity, user, tools, started, t0, res, ctx, audit,
                   previous + ctx.denials, cmd_timeout, concurrency, retries_before)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run one task with the NERV harness, or resume a session")
    ap.add_argument("task", nargs="?", help="path to a task directory, e.g. tasks/001-fizzbuzz")
    ap.add_argument("--resume", metavar="SESSION", help="continue a session (id or unique prefix)")
    ap.add_argument("--message", help="with --resume: a follow-up instruction")
    ap.add_argument("--steps", type=int, help="with --resume: step budget for this continuation")
    ap.add_argument("--identity", help="role for company data (analyst, hr, admin); overrides the task's")
    ap.add_argument("--user", default=os.environ.get("USER") or "unknown", help="who is running this (audit log)")
    ap.add_argument("--runs", default="runs", help="folder for sessions and the audit log")
    ap.add_argument("--provider", default="anthropic", choices=["anthropic", "openai", "ollama", "nvidia"])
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
    # context settings: None = default for a new run, or the session's own value on --resume
    ap.add_argument("--context-window", type=int, help="tokens the model accepts (default 200000)")
    ap.add_argument("--compact-at", type=float, help="compact above this share of the window (default 0.75)")
    ap.add_argument("--compaction", choices=["model", "mechanical", "off"], help="summary method (default model)")
    ap.add_argument("--keep-turns", type=int, help="assistant turns kept verbatim when compacting (default 4)")
    ap.add_argument("--max-result-chars", type=int, help="longer tool results are cut; bash/read are saved (default 10000)")
    ap.add_argument("--no-cache", action="store_true", help="disable Anthropic prompt caching")
    # Milestone 6: None = default for a new run, or the session's own value on --resume
    ap.add_argument("--parallel", choices=MODES, help="tool calls of one turn: safe = reading tools at once, "
                    "writing tools alone (default); all = every call at once; off = one after another")
    ap.add_argument("--max-parallel", type=int, help="tool calls running at the same time (default 8)")
    ap.add_argument("--max-subagents", type=int, help="sub-agents running at the same time (default 3)")
    ap.add_argument("--subagent-steps", type=int, help="step budget of each sub-agent (default 15)")
    ap.add_argument("--no-thinking", action="store_true", help="nvidia: answer without a reasoning trace")
    ap.add_argument("--reasoning-budget", type=int, default=16384, help="nvidia: max reasoning tokens (default 16384)")
    ap.add_argument("--temperature", type=float, help="OpenAI-compatible providers (nvidia default 1.0)")
    ap.add_argument("--top-p", type=float, help="OpenAI-compatible providers (nvidia default 0.95)")
    ap.add_argument("--show-stream", action="store_true",
                    help="print the model's reasoning (dim) and text live to stderr while it streams")
    args = ap.parse_args(argv)
    if bool(args.task) == bool(args.resume):
        ap.error("give either a task directory or --resume SESSION")
    if args.resume and (args.identity or args.protocol != "tools"):
        ap.error("--resume keeps the session's role and protocol; --identity/--protocol cannot change them")
    if not args.resume and (args.message or args.steps):
        ap.error("--message and --steps only apply with --resume")

    def show(kind: str, text: str) -> None:
        sys.stderr.write(f"\033[2m{text}\033[0m" if kind == "reasoning" else text)
        sys.stderr.flush()

    model = get_model(args.provider, args.model, cache=not args.no_cache, thinking=not args.no_thinking,
                      reasoning_budget=args.reasoning_budget, temperature=args.temperature, top_p=args.top_p,
                      on_delta=show if args.show_stream else None)
    overrides = {k: v for k, v in {"window": args.context_window, "compact_at": args.compact_at,
                                   "keep_turns": args.keep_turns, "mode": args.compaction,
                                   "max_result_chars": args.max_result_chars}.items() if v is not None}
    conc = {k: v for k, v in {"parallel": args.parallel, "max_parallel": args.max_parallel,
                              "max_subagents": args.max_subagents,
                              "subagent_steps": args.subagent_steps}.items() if v is not None}
    limits = SandboxLimits(network=args.network, cpus=args.cpus, memory=args.memory, pids=args.pids)
    runs = Path(args.runs)
    audit = AuditLog(runs / "audit.jsonl")
    current = {}

    def announce(session):
        current["id"] = session.id
        print(f"session: {session.id}", file=sys.stderr)

    sandbox = LocalSandbox() if args.local else DockerSandbox(image=args.image, limits=limits)
    try:
        with sandbox:
            if args.resume:
                current["id"] = args.resume
                traj = resume_session(args.resume, model, sandbox, runs, message=args.message, max_steps=args.steps,
                                      cmd_timeout=args.timeout, user=args.user, audit=audit,
                                      context_overrides=overrides, concurrency_overrides=conc)
            else:
                traj = run_task(load_task(args.task), model, sandbox, runs, cmd_timeout=args.timeout,
                                protocol=args.protocol, identity=args.identity, user=args.user, audit=audit,
                                announce=announce, context=ContextConfig(**overrides),
                                concurrency=ConcurrencyConfig(**conc))
    except KeyboardInterrupt:
        if current.get("id"):
            print(f"\ninterrupted; session saved. Continue with: python3 -m harness.run --resume {current['id']}",
                  file=sys.stderr)
        return 130
    u = traj["usage"]
    print(f"{traj['task_id']}: {traj['exit_status']} in {traj['steps']} steps, {traj['wall_s']}s, "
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
    if traj.get("max_prompt_tokens"):
        cached = u.get("cache_read_input_tokens", 0)
        print(f"  context: largest prompt {traj['max_prompt_tokens']} tokens; cache read {cached}, "
              f"cache written {u.get('cache_creation_input_tokens', 0)}; compactions {len(traj['compactions'])}; "
              f"outputs saved to .nerv/out: {traj['spilled_outputs']}"
              + (f"; reasoning {traj['reasoning_chars']} chars" if traj.get("reasoning_chars") else ""))
    for batch in traj.get("subagents") or []:
        names = ", ".join(f"{a['name']} ({a['exit_status']})" for a in batch["agents"])
        print(f"  sub-agents: {len(batch['agents'])} in {batch['batch_wall_s']}s, at most {batch['max_concurrent']} "
              f"at once (limit {batch['limit']}), sequential ~{batch['sum_run_s']}s: {names}")
    if (traj.get("api_retries") or {}).get("retries"):
        r = traj["api_retries"]
        print(f"  API retries: {r['retries']} {r['by_status']}, waited {r['waited_s']}s")
    if traj.get("session"):
        print(f"session: {traj['session']}  (python3 -m harness.sessions show {traj['session']})")
    print(f"trajectory: {traj['path']}")
    return 0 if traj["check"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
