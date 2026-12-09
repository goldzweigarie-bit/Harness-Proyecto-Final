"""Context management (Milestone 5): how big is the conversation, and what to do when it grows.

Token accounting
  The API reports how many tokens each request's prompt had (usage). That is exact, so the
  tracker anchors on it: projected size = prompt tokens of the last request + its output + an
  estimate (characters / 4) of only the messages added since. No extra requests are made.
  With prompt caching the prompt = input + cache writes + cache reads (models.prompt_tokens).

Compaction
  Above `compact_at` x the context window, the middle of the conversation is replaced by a
  summary. Kept verbatim: the first user message (the task) and the last `keep_turns` assistant
  turns with their tool results. The cut is always placed just before an assistant message, so
  every tool_use keeps its tool_result and user/assistant turns still alternate.

    before:  user(task) a1 r1 a2 r2 a3 r3 a4 r4 a5 r5          keep_turns = 2
    after:   user(task + summary of a1..r3)  a4 r4 a5 r5

  The summary comes from the model (a separate request without tools) or, with
  mode="mechanical" or if that request fails, from a deterministic list of the steps taken.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from .models import prompt_tokens

CHARS_PER_TOKEN = 4
SUMMARY_HEADER = "[Summary of earlier steps, written when the conversation was compacted]"
SUMMARY_SYSTEM = (
    "You compress the history of an agent's work so it can continue in a fresh context. "
    "Write a factual summary in plain text: the goal; what was done, step by step; files created or "
    "changed with their paths; exact figures, identifiers, query results and error messages that "
    "may matter later; what was refused or failed; what remains to do. Do not invent anything. "
    "At most 400 words."
)
MAX_RESULT_IN_SUMMARY_PROMPT = 1_500


def estimate(obj) -> int:
    """Rough token count: characters / 4 of the JSON text. Used only between API anchors."""
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return len(text) // CHARS_PER_TOKEN + 1


@dataclass
class ContextConfig:
    window: int = 200_000          # tokens the model accepts; set it per model
    compact_at: float = 0.75       # compact when the projected prompt exceeds this share of the window
    keep_turns: int = 4            # assistant turns kept verbatim after compaction
    mode: str = "model"            # model | mechanical | off
    max_result_chars: int = 10_000 # longer tool results are cut; bash/read results are saved in full first

    @property
    def limit(self) -> int:
        return int(self.window * self.compact_at)


@dataclass
class ContextTracker:
    """Projects the size of the next prompt from the last exact count plus estimates."""
    base: int = 0                  # system prompt + tool definitions, estimated
    anchor_tokens: int | None = None
    anchor_len: int = 0
    history: list[int] = field(default_factory=list)   # exact prompt size of each request

    def record(self, usage: dict, n_messages_sent: int) -> int:
        size = prompt_tokens(usage)
        if size:
            self.anchor_tokens, self.anchor_len = size + usage.get("output_tokens", 0), n_messages_sent
            self.history.append(size)
        return size

    def projected(self, messages: list[dict]) -> int:
        if self.anchor_tokens is None or self.anchor_len > len(messages):
            return self.base + estimate(messages)
        new = messages[self.anchor_len + 1:]           # +1: the model's reply is already counted as output
        return self.anchor_tokens + (estimate(new) if new else 0)

    def reset(self) -> None:
        self.anchor_tokens, self.anchor_len = None, 0


# ------------------------------------------------------------------ compaction

def cut_index(messages: list[dict], keep_turns: int) -> int | None:
    """Index of the first message to keep verbatim (always an assistant message), or None when
    there is nothing worth compacting."""
    assistant_idx = [i for i, m in enumerate(messages) if m["role"] == "assistant" and i > 0]
    if len(assistant_idx) <= keep_turns:
        return None
    cut = assistant_idx[-keep_turns] if keep_turns > 0 else len(messages)
    return cut if cut > 1 else None


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for b in content:
        if b["type"] == "text":
            parts.append(b["text"])
        elif b["type"] == "tool_use":
            parts.append(f"CALL {b['name']} {json.dumps(b['input'], ensure_ascii=False)}")
        elif b["type"] == "tool_result":
            body = b["content"]
            if len(body) > MAX_RESULT_IN_SUMMARY_PROMPT:
                body = body[:MAX_RESULT_IN_SUMMARY_PROMPT] + f" ... [{len(body) - MAX_RESULT_IN_SUMMARY_PROMPT} chars cut]"
            parts.append(("RESULT (error) " if b.get("is_error") else "RESULT ") + body)
    return "\n".join(parts)


def render(messages: list[dict]) -> str:
    return "\n\n".join(f"--- {m['role']} ---\n{_text_of(m['content'])}" for m in messages)


def mechanical_summary(messages: list[dict]) -> str:
    """No model needed: one line per tool call, with the outcome and the start of the result."""
    results = {}
    for m in messages:
        if m["role"] == "user" and isinstance(m["content"], list):
            for b in m["content"]:
                if b["type"] == "tool_result":
                    results[b["tool_use_id"]] = b
    lines = []
    for m in messages:
        if m["role"] != "assistant" or isinstance(m["content"], str):
            continue
        for b in m["content"]:
            if b["type"] == "text" and b["text"].strip():
                lines.append(f"- note: {b['text'].strip()[:200]}")
            elif b["type"] == "tool_use":
                r = results.get(b["id"], {})
                status = "error" if r.get("is_error") else "ok"
                first = (r.get("content") or "").strip().replace("\n", " | ")[:160]
                lines.append(f"- {b['name']} {json.dumps(b['input'], ensure_ascii=False)[:160]} -> {status}: {first}")
    return "Steps taken so far (mechanical summary):\n" + "\n".join(lines)


def summarize(model, messages: list[dict], mode: str) -> tuple[str, str, dict]:
    """(summary, method actually used, usage of the summary request)."""
    if mode == "model":
        prompt = render(messages) + "\n\nSummarize the history above as instructed."
        try:
            if hasattr(model, "summarize"):
                text, usage = model.summarize(prompt)
            else:
                text, usage = model.query(SUMMARY_SYSTEM, [{"role": "user", "content": prompt}])
            if text.strip():
                return text.strip(), "model", usage
        except Exception as e:   # the summary is an optimisation: never let it kill the run
            return mechanical_summary(messages) + f"\n(model summary failed: {type(e).__name__})", "mechanical", {}
    return mechanical_summary(messages), "mechanical", {}


def compact(model, messages: list[dict], cfg: ContextConfig) -> dict | None:
    """Compact `messages` in place. Returns a record of what happened, or None if nothing to do."""
    cut = cut_index(messages, cfg.keep_turns)
    if cut is None:
        return None
    first, middle = messages[0], messages[1:cut]
    summary, method, usage = summarize(model, middle, cfg.mode)
    task_text = _text_of(first["content"])
    new_first = {"role": "user", "content": f"{task_text}\n\n{SUMMARY_HEADER}\n{summary}"}
    before = estimate(messages)
    messages[:] = [new_first] + messages[cut:]
    return {"keep_from": cut, "removed_messages": cut - 1, "first": new_first, "method": method,
            "summary_chars": len(summary), "estimated_before": before, "estimated_after": estimate(messages),
            "summary_usage": usage}
