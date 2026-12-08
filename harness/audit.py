"""Tamper-evident audit log (Milestone 4).

One append-only JSONL file for all sessions (runs/audit.jsonl). Every tool call is one
record: when, which session, which user and role, which tool, the full input, the outcome
(ok | error | denied | withheld), what was refused, and a SHA-256 of the result.

Hash chain: each record stores the hash of the previous record ("prev") and its own hash
("hash") = SHA-256 of the record's canonical JSON without "hash". Editing, deleting or
reordering any past line breaks every hash after it, so `verify` finds the first bad line.
(This detects tampering; it does not prevent someone from rewriting the whole file.)

Appends take an exclusive file lock (fcntl.flock) around "read last hash + write line", so
several harness processes can log at once (Milestone 6) without breaking the chain.

    python3 -m harness.audit verify
    python3 -m harness.audit query --role analyst --outcome denied
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64
DEFAULT_PATH = Path("runs") / "audit.jsonl"


def _digest(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _last_hash(f) -> str:
    """Hash of the last record in an open file, reading backwards from the end."""
    f.seek(0, os.SEEK_END)
    end = f.tell()
    if end == 0:
        return GENESIS
    pos, chunk = end, b""
    while pos > 0:
        step = min(4096, pos)
        pos -= step
        f.seek(pos)
        chunk = f.read(step) + chunk
        lines = chunk.rstrip(b"\n").split(b"\n")
        if len(lines) > 1 or pos == 0:
            return json.loads(lines[-1])["hash"]
    return GENESIS


class AuditLog:
    def __init__(self, path: str | Path = DEFAULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict) -> dict:
        record = {"ts": datetime.now(timezone.utc).isoformat(), **record}
        with open(self.path, "a+b") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                record["prev"] = _last_hash(f)
                record["hash"] = _digest(record)
                f.seek(0, os.SEEK_END)
                f.write((json.dumps(record, ensure_ascii=False) + "\n").encode())
                f.flush()
                os.fsync(f.fileno())
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
        return record

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]


def outcome_of(result, new_denials: list[dict]) -> str:
    if any("denied" in d for d in new_denials):
        return "denied"
    if result.is_error:
        return "error"
    if any("withheld" in d for d in new_denials):
        return "withheld"
    return "ok"


def log_tool_call(ctx, step: int, call, result, new_denials: list[dict], exec_s: float) -> dict:
    """One audit record per tool call. The input is kept in full; the result only as a hash
    and a size, so the audit log never becomes a second copy of the data."""
    rec = {
        "event": "tool_call", "session": ctx.session_id, "user": ctx.user, "role": ctx.identity,
        "step": step, "call_id": call.id, "tool": call.name, "input": call.input,
        "outcome": outcome_of(result, new_denials), "exec_s": exec_s,
        "result_sha256": hashlib.sha256(result.content.encode()).hexdigest(), "result_chars": len(result.content),
    }
    for d in new_denials:
        for k in ("denied", "withheld"):
            if k in d:
                rec[k] = sorted(set(rec.get(k, [])) | set(d[k]))
    return ctx.audit.append(rec)


def verify(path: str | Path = DEFAULT_PATH) -> tuple[bool, int, str]:
    """(ok, records checked, message). Stops at the first broken link."""
    path = Path(path)
    if not path.exists():
        return True, 0, "no audit log yet"
    prev = GENESIS
    lines = path.read_text().splitlines()
    for n, line in enumerate(lines, 1):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            return False, n - 1, f"line {n}: not valid JSON"
        if rec.get("prev") != prev:
            return False, n - 1, f"line {n}: chain broken (a record before it was changed, removed or reordered)"
        if _digest(rec) != rec.get("hash"):
            return False, n - 1, f"line {n}: content does not match its hash (the record was edited)"
        prev = rec["hash"]
    return True, len(lines), f"{len(lines)} records, chain intact"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Inspect the NERV audit log")
    ap.add_argument("--log", default=str(DEFAULT_PATH))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify", help="check the hash chain")
    q = sub.add_parser("query", help="filter records")
    for f in ("session", "user", "role", "tool", "outcome", "event"):
        q.add_argument(f"--{f}")
    q.add_argument("--json", action="store_true", help="print full records")
    args = ap.parse_args(argv)

    if args.cmd == "verify":
        ok, n, msg = verify(args.log)
        print(("OK: " if ok else "TAMPERED: ") + msg)
        return 0 if ok else 1

    rows = AuditLog(args.log).records()
    for f in ("session", "user", "role", "tool", "outcome", "event"):
        v = getattr(args, f)
        if v:
            rows = [r for r in rows if str(r.get(f)) == v]
    for r in rows:
        if args.json:
            print(json.dumps(r, ensure_ascii=False))
        else:
            what = r.get("tool") or r.get("event")
            extra = r.get("denied") or r.get("withheld") or ""
            who = f"{r.get('user') or '-'}/{r.get('role') or '-'}"
            print(f"{r['ts'][:19]}  {(r.get('session') or '')[:40]:40}  {who:16} {what:14} {r.get('outcome', ''):8} {extra}")
    print(f"{len(rows)} records", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
