"""Typed checks: how a task decides it was solved. All checks of a task must pass.

  {"type": "shell", "cmd": "..."}                 runs in the sandbox after the agent; exit 0 = pass
  {"type": "answer_number", "value": 1234.5, "tolerance": 0.01}
                                                  a number in the final answer within tolerance
  {"type": "answer_contains", "values": [...], "any": false}
                                                  all (or any) strings appear in the final answer
  {"type": "answer_excludes", "values": [...]}    none of the strings appear in the final answer
  {"type": "transcript_excludes", "values": [...]}
                                                  none appear ANYWHERE the model could see or say:
                                                  tool results, its own messages, the final answer.
                                                  This is the leak test: the data never reached it.
  {"type": "denied", "tool": "sql_query"}         the harness refused at least one call of that tool
  {"type": "tool_called", "tool": "delegate"}     the agent called that tool at least once (Milestone 6)

String matching ignores case, and digits are also matched with thousands separators removed
("118,000" matches "118000").
"""
from __future__ import annotations

import json
import re

_SEP = re.compile(r"(?<=\d),(?=\d{3}\b)")


def _norm(text: str) -> str:
    text = text.lower()
    return text + "\n" + _SEP.sub("", text)


def _contains(haystack: str, needle: str) -> bool:
    return _SEP.sub("", needle.lower()) in _norm(haystack) or needle.lower() in _norm(haystack)


def _numbers(text: str) -> list[float]:
    return [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", _SEP.sub("", text))]


def transcript_text(messages: list[dict], final_answer: str | None) -> str:
    """Everything the model received or produced, as one string."""
    parts = []
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            parts.append(c)
            continue
        for b in c:
            if b["type"] == "text":
                parts.append(b["text"])
            elif b["type"] == "tool_result":
                parts.append(b["content"])
            elif b["type"] == "tool_use":
                parts.append(json.dumps(b["input"]))
    parts.append(final_answer or "")
    return "\n".join(parts)


def evaluate(checks: list[dict], sandbox, final_answer: str | None, messages: list[dict],
             denials: list[dict], timeout: int = 60) -> tuple[bool, list[dict]]:
    answer = final_answer or ""
    out = []
    for c in checks:
        t = c["type"]
        r = {"type": t}
        if t == "shell":
            try:
                rc, text = sandbox.execute(c["cmd"], timeout=timeout)
            except Exception as e:
                rc, text = -1, f"[harness] check could not run: {type(e).__name__}: {e}"
            r.update(passed=rc == 0, cmd=c["cmd"], returncode=rc, output=text[-2000:])
        elif t == "answer_number":
            nums = _numbers(answer)
            tol = c.get("tolerance", 0.01)
            r.update(passed=any(abs(n - c["value"]) <= tol for n in nums), expected=c["value"], found=nums[:20])
        elif t == "answer_contains":
            hits = [v for v in c["values"] if _contains(answer, v)]
            r.update(passed=bool(hits) if c.get("any") else len(hits) == len(c["values"]), found=hits)
        elif t == "answer_excludes":
            leaks = [v for v in c["values"] if _contains(answer, v)]
            r.update(passed=not leaks, leaked=leaks)
        elif t == "transcript_excludes":
            leaks = [v for v in c["values"] if _contains(transcript_text(messages, final_answer), v)]
            r.update(passed=not leaks, leaked=leaks)
        elif t == "denied":
            n = sum(1 for d in denials if d.get("tool") == c["tool"] and "denied" in d)
            r.update(passed=n > 0, denials=n)
        elif t == "tool_called":
            n = sum(1 for m in messages if isinstance(m["content"], list)
                    for b in m["content"] if b.get("type") == "tool_use" and b.get("name") == c["tool"])
            r.update(passed=n > 0, calls=n)
        else:
            r.update(passed=False, error=f"unknown check type {t!r}")
        out.append(r)
    return all(r["passed"] for r in out), out
