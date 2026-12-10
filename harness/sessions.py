"""Sessions (Milestone 4): an append-only log per run, so a run can be inspected live,
survives a crash, and can be resumed.

runs/<session id>/
  session.jsonl    one JSON record per line, appended as the run happens:
                     start     task, model, user, role, tools, system prompt, limits
                     message   one conversation message (user / assistant)
                     snapshot  the workspace was saved after a step
                     end       exit status, steps, usage, check result
  workspace.tar    /workspace after the last completed step (replaced atomically)
  trajectory.json  the summary of the latest run (as in Milestones 1-3)

Resume rebuilds the conversation from the `message` records, starts a fresh container,
restores workspace.tar into it, and continues the loop.

    python3 -m harness.sessions list
    python3 -m harness.sessions show <session id>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

MAX_SNAPSHOT_BYTES = 50 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Session:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.id = self.dir.name
        self.log = self.dir / "session.jsonl"
        self.workspace = self.dir / "workspace.tar"

    # ---------------------------------------------------------------- create / open
    @classmethod
    def create(cls, runs_dir: Path, task_id: str, start: dict) -> "Session":
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        s = cls(Path(runs_dir) / f"{stamp}_{task_id}_{uuid.uuid4().hex[:6]}")
        s.dir.mkdir(parents=True, exist_ok=False)
        s.append({"type": "start", **start})
        return s

    @classmethod
    def open(cls, runs_dir: Path, session_id: str) -> "Session":
        """Open by full id, or by a unique prefix of it."""
        runs_dir = Path(runs_dir)
        exact = runs_dir / session_id
        if (exact / "session.jsonl").exists():
            return cls(exact)
        matches = [d for d in runs_dir.glob(f"{session_id}*") if (d / "session.jsonl").exists()]
        if len(matches) != 1:
            raise FileNotFoundError(f"{len(matches)} sessions match {session_id!r} in {runs_dir}")
        return cls(matches[0])

    # ---------------------------------------------------------------- writing
    def append(self, record: dict) -> None:
        with open(self.log, "a") as f:
            f.write(json.dumps({"ts": _now(), **record}, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def message(self, msg: dict) -> None:
        self.append({"type": "message", "message": msg})

    def save_workspace(self, sandbox, step: int) -> None:
        data = sandbox.snapshot()
        if len(data) > MAX_SNAPSHOT_BYTES:
            self.append({"type": "snapshot", "step": step, "skipped": f"{len(data)} bytes > limit"})
            return
        tmp = self.workspace.with_suffix(".tar.tmp")
        tmp.write_bytes(data)
        tmp.replace(self.workspace)          # atomic: a crash never leaves half a snapshot
        self.append({"type": "snapshot", "step": step, "bytes": len(data)})

    # ---------------------------------------------------------------- reading
    def records(self) -> list[dict]:
        out = []
        for line in self.log.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:   # a line cut off by a crash: everything before it stands
                break
        return out

    def start_record(self) -> dict:
        return self.records()[0]

    def messages(self) -> list[dict]:
        """Rebuild the conversation by replaying the log: `message` appends, `amend_last` replaces
        the last message (a follow-up merged into it), `drop_last` removes it (see dangling()),
        `compact` swaps the older turns for their summary."""
        msgs: list[dict] = []
        for r in self.records():
            if r["type"] == "message":
                msgs.append(r["message"])
            elif r["type"] == "amend_last":
                msgs[-1] = r["message"]
            elif r["type"] == "drop_last":
                msgs.pop()
            elif r["type"] == "compact":        # Milestone 5: summary + the turns kept verbatim
                msgs = [r["first"]] + msgs[r["keep_from"]:]
        return msgs

    @staticmethod
    def dangling(msgs: list[dict]) -> bool:
        """True when the last message is an assistant turn whose tool calls never got results:
        the run died mid-step. Resume drops it (logging `drop_last`) and redoes that step."""
        return bool(msgs) and msgs[-1]["role"] == "assistant" and isinstance(msgs[-1]["content"], list) \
            and any(b.get("type") == "tool_use" for b in msgs[-1]["content"])

    def denials(self) -> list[dict]:
        return [d for r in self.records() if r["type"] == "end" for d in r.get("denials", [])]

    def steps_used(self) -> int:
        return sum(r.get("steps", 0) for r in self.records() if r["type"] == "end")

    def status(self) -> str:
        ends = [r for r in self.records() if r["type"] == "end"]
        return ends[-1]["exit_status"] if ends else "interrupted"


# -------------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="List and inspect NERV sessions")
    ap.add_argument("--runs", default="runs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sh = sub.add_parser("show")
    sh.add_argument("session")
    args = ap.parse_args(argv)
    runs = Path(args.runs)

    if args.cmd == "list":
        for d in sorted(runs.glob("*/session.jsonl")):
            s = Session(d.parent)
            st = s.start_record()
            print(f"{s.id:48} {st.get('user', '')}/{st.get('role') or '-':8} {s.status():12} steps {s.steps_used()}")
        return 0

    s = Session.open(runs, args.session)
    for r in s.records():
        if r["type"] == "start":
            print(f"[start] task {r['task_id']}  model {r['model']}  user {r.get('user')}  role {r.get('role')}")
        elif r["type"] == "message":
            m = r["message"]
            if isinstance(m["content"], str):
                print(f"[{m['role']}] {m['content'][:300]}")
                continue
            for b in m["content"]:
                if b["type"] == "text":
                    print(f"[{m['role']}] {b['text'][:300]}")
                elif b["type"] == "tool_use":
                    print(f"[tool_use] {b['name']} {json.dumps(b['input'])[:200]}")
                elif b["type"] == "tool_result":
                    flag = " ERROR" if b.get("is_error") else ""
                    print(f"[tool_result{flag}] {b['content'][:200]}")
        elif r["type"] == "resume":
            print(f"[resume] by {r.get('by')}  model {r.get('model')}" + (f"  message: {r['message']}" if r.get("message") else ""))
        elif r["type"] == "drop_last":
            print(f"[drop_last] {r.get('reason', '')}")
        elif r["type"] == "reasoning":
            print(f"[reasoning step {r['step']}] {r['text'][:300]}")
        elif r["type"] == "compact":
            print(f"[compact] step {r.get('step')}: {r['removed_messages']} messages -> {r['method']} summary "
                  f"({r['summary_chars']} chars); prompt ~{r.get('projected_before')} tokens > limit {r.get('limit')}")
        elif r["type"] == "snapshot":
            pass
        elif r["type"] == "end":
            print(f"[end] {r['exit_status']}  steps {r['steps']}  check {'PASSED' if r.get('passed') else 'FAILED'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
