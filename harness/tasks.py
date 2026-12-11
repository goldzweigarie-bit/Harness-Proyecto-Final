"""Tasks live in tasks/<id>/: task.json, plus an optional files/ folder copied into /workspace.

task.json fields:
  id            defaults to the folder name
  instruction   what the agent is asked to do
  check         (Milestone 1) one shell command run in the sandbox; exit 0 = pass
  checks        (Milestone 3) a list of typed checks, all must pass (see checks.py)
  tools         tool names offered to the model; default: read, write, edit, bash
  identity      who the agent acts as for company data: analyst | hr | admin
  setup         (Milestone 5) shell command run in the sandbox before the agent starts, e.g. to
                generate large input files; the agent never sees it
  max_steps     default 30
  category      (Milestone 7) benchmark group: general | sql | acl | docs | logs; default general

A task folder may also hold solution.json (Milestone 7): a reference run that solves it, replayed
by models.OracleModel to prove the checks can pass. It is never copied into the sandbox.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_TOOLS = ["read", "write", "edit", "bash"]


@dataclass
class Task:
    id: str
    instruction: str
    checks: list[dict]
    files_dir: Path | None = None
    max_steps: int = 30
    tools: list[str] = field(default_factory=lambda: list(DEFAULT_TOOLS))
    identity: str | None = None
    path: Path | None = None
    setup: str | None = None
    category: str = "general"

    @property
    def solution(self) -> dict | None:
        """The reference solution (solution.json), if the task has one."""
        f = self.path / "solution.json" if self.path else None
        return json.loads(f.read_text()) if f and f.exists() else None

    @property
    def check(self) -> str | None:
        """The shell command of a Milestone 1 task (kept for older code and tests)."""
        shell = [c["cmd"] for c in self.checks if c["type"] == "shell"]
        return shell[0] if shell else None


def load_task(path: str | Path) -> Task:
    path = Path(path)
    spec = json.loads((path / "task.json").read_text())
    checks = list(spec.get("checks", []))
    if "check" in spec:
        checks.insert(0, {"type": "shell", "cmd": spec["check"]})
    if not checks:
        raise ValueError(f"{path}: a task needs `check` or `checks`")
    files = path / "files"
    return Task(
        id=spec.get("id", path.name),
        instruction=spec["instruction"],
        checks=checks,
        files_dir=files if files.is_dir() else None,
        max_steps=spec.get("max_steps", 30),
        tools=spec.get("tools", list(DEFAULT_TOOLS)),
        identity=spec.get("identity"),
        path=path.resolve(),
        setup=spec.get("setup"),
        category=spec.get("category", "general"),
    )
