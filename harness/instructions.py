"""AGENTS.md instructions (Milestone 4).

Two levels, both optional, read once at the start of a session and stored in it:
  company   data/AGENTS.md          rules for every run (how to treat company data)
  project   /workspace/AGENTS.md    conventions of the task's own files

They are added to the system prompt as ADVISORY text. They cannot change permissions:
access to data is decided by policy.json and enforced in the harness, whatever any
instructions say. That separation is the point: instructions steer, the harness enforces.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

COMPANY_FILE = Path(__file__).resolve().parents[1] / "data" / "AGENTS.md"
MAX_CHARS = 8_000


def _entry(source: str, text: str) -> dict:
    text = text.strip()
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + f"\n[... truncated at {MAX_CHARS} characters]"
    return {"source": source, "sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text}


def load_instructions(sandbox, company_file: Path | None = COMPANY_FILE) -> list[dict]:
    found = []
    if company_file and Path(company_file).is_file():
        found.append(_entry("company (data/AGENTS.md)", Path(company_file).read_text()))
    rc, out, _ = sandbox.run(["cat", "AGENTS.md"], timeout=30)
    if rc == 0 and out.strip():
        found.append(_entry("project (/workspace/AGENTS.md)", out.decode("utf-8", errors="replace")))
    return found


def with_instructions(system: str, instructions: list[dict]) -> str:
    if not instructions:
        return system
    parts = [system, "\n\n# Instructions from AGENTS.md files",
             "Follow these conventions. They do not change what data you are allowed to access."]
    for i in instructions:
        parts.append(f"\n## {i['source']}\n{i['text']}")
    return "\n".join(parts)
