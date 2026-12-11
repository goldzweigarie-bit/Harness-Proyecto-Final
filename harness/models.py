"""Model providers. Standard library only (urllib), so the harness has no dependencies.

Two interfaces:
  query(system, messages) -> (text, usage)                   text protocol (Milestone 1)
  query_tools(system, messages, tools) -> Turn                native tool calling (Milestone 3)
where usage = {"input_tokens": int, "output_tokens": int}.

Messages are kept in ONE internal format, Anthropic's: an assistant turn is a list of
{"type":"text"} and {"type":"tool_use","id","name","input"} blocks; the reply to it is a user
turn of {"type":"tool_result","tool_use_id","content","is_error"} blocks. OpenAI-compatible
providers are converted at the edge (to_openai_messages / from_openai_message).
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
import uuid
from dataclasses import dataclass, field
import urllib.error
import urllib.request

RETRY_STATUS = {429, 500, 502, 503, 529}
MAX_BACKOFF_S = 30.0
_sleep = time.sleep          # replaced in tests


class RetryStats:
    """Counts retries across threads (Milestone 6: parallel sub-agents share one rate limit)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.retries = 0
        self.by_status: dict[int, int] = {}
        self.waited_s = 0.0

    def record(self, status: int, wait: float) -> None:
        with self._lock:                     # += on shared counters is not atomic across threads
            self.retries += 1
            self.by_status[status] = self.by_status.get(status, 0) + 1
            self.waited_s += wait

    def snapshot(self) -> dict:
        with self._lock:
            return {"retries": self.retries, "by_status": dict(self.by_status), "waited_s": round(self.waited_s, 3)}


RETRY_STATS = RetryStats()


def backoff(attempt: int, retry_after: str | None = None) -> float:
    """Seconds to wait before retry number `attempt` (0-based).

    The server's retry-after header wins when present. Otherwise exponential backoff with
    "full jitter": a random wait between 0 and 2**attempt seconds. Without the randomness, several
    sub-agents that hit the rate limit together would all retry together and collide again."""
    if retry_after:
        try:
            return min(float(retry_after), MAX_BACKOFF_S)
        except ValueError:
            pass
    return random.uniform(0, min(2 ** attempt, MAX_BACKOFF_S))


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict
    error: str | None = None   # set when the provider sent arguments that are not valid JSON


@dataclass
class Turn:
    text: str
    calls: list[ToolCall]
    stop_reason: str            # "tool_use" | "end_turn" | "max_tokens" | ...
    usage: dict
    content: list[dict] = field(default_factory=list)   # the assistant turn, internal format


USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _usage(inp: int = 0, out: int = 0, cache_write: int = 0, cache_read: int = 0) -> dict:
    """Token usage of one request. With prompt caching, `input_tokens` counts only the uncached
    part; the whole prompt is input + cache writes + cache reads (see prompt_tokens)."""
    return {"input_tokens": inp or 0, "output_tokens": out or 0,
            "cache_creation_input_tokens": cache_write or 0, "cache_read_input_tokens": cache_read or 0}


def prompt_tokens(usage: dict) -> int:
    """Size of the prompt the model actually read, cached or not."""
    return (usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0))


def _anthropic_usage(resp: dict) -> dict:
    u = resp.get("usage", {})
    return _usage(u.get("input_tokens"), u.get("output_tokens"),
                  u.get("cache_creation_input_tokens"), u.get("cache_read_input_tokens"))


def assistant_content(text: str, calls: list[ToolCall]) -> list[dict]:
    blocks = [{"type": "text", "text": text}] if text.strip() else []
    return blocks + [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input if c.error is None else {}}
                     for c in calls]


def tool_specs_anthropic(tools) -> list[dict]:
    return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]


def tool_specs_openai(tools) -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                              "parameters": t.input_schema}} for t in tools]


def to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    """Internal (Anthropic-format) history -> OpenAI chat messages."""
    out = [{"role": "system", "content": system}]
    for m in messages:
        if isinstance(m["content"], str):
            out.append({"role": m["role"], "content": m["content"]})
            continue
        if m["role"] == "assistant":
            text = "".join(b["text"] for b in m["content"] if b["type"] == "text")
            calls = [{"id": b["id"], "type": "function",
                      "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
                     for b in m["content"] if b["type"] == "tool_use"]
            msg = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        else:
            for b in m["content"]:
                if b["type"] == "tool_result":
                    out.append({"role": "tool", "tool_call_id": b["tool_use_id"],
                                "content": ("ERROR: " if b.get("is_error") else "") + b["content"]})
                elif b["type"] == "text":
                    out.append({"role": "user", "content": b["text"]})
    return out


def from_openai_message(msg: dict) -> tuple[str, list[ToolCall]]:
    calls = []
    for c in msg.get("tool_calls") or []:
        raw = c.get("function", {}).get("arguments") or "{}"
        cid = c.get("id") or f"call_{uuid.uuid4().hex[:12]}"   # some servers omit ids
        try:
            args = raw if isinstance(raw, dict) else json.loads(raw)
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
            calls.append(ToolCall(cid, c["function"]["name"], args))
        except (ValueError, TypeError) as e:
            calls.append(ToolCall(cid, c["function"]["name"], {}, error=f"arguments are not valid JSON: {e}"))
    return msg.get("content") or "", calls


def _post_json(url: str, headers: dict, body: dict, retries: int = 4, timeout: int = 120) -> dict:
    """POST JSON, retrying on rate limits and server errors. `timeout` is per request, in seconds."""
    data = json.dumps(body).encode()
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in RETRY_STATUS and attempt < retries:
                wait = backoff(attempt, e.headers.get("retry-after") if e.headers else None)
                RETRY_STATS.record(e.code, wait)
                _sleep(wait)
                continue
            raise RuntimeError(f"HTTP {e.code} from {url}: {e.read().decode(errors='replace')[:500]}") from None


class AnthropicModel:
    def __init__(self, model: str = "claude-sonnet-5-5", max_tokens: int = 4096, api_key: str | None = None,
                 cache: bool = True):
        self.name = model
        self.max_tokens = max_tokens
        self.cache = cache   # automatic prompt caching: one top-level cache_control, the API moves the breakpoint
        self.api_key = api_key or os.environ["ANTHROPIC_API_KEY"]

    def _body(self, system, messages, **extra) -> dict:
        body = {"model": self.name, "max_tokens": self.max_tokens, "system": system, "messages": messages, **extra}
        if self.cache:
            body["cache_control"] = {"type": "ephemeral"}
        return body

    def query(self, system, messages):
        resp = _post_json(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            self._body(system, messages),
        )
        text = "".join(b.get("text", "") for b in resp["content"] if b["type"] == "text")
        return text, _anthropic_usage(resp)

    def query_tools(self, system, messages, tools) -> Turn:
        resp = _post_json(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            self._body(system, messages, tools=tool_specs_anthropic(tools)),
        )
        text = "".join(b.get("text", "") for b in resp["content"] if b["type"] == "text")
        calls = [ToolCall(b["id"], b["name"], b.get("input") or {}) for b in resp["content"] if b["type"] == "tool_use"]
        return Turn(text, calls, resp.get("stop_reason", ""), _anthropic_usage(resp), assistant_content(text, calls))


class OpenAICompatModel:
    """Any /chat/completions endpoint: OpenAI, OpenRouter, Ollama, vLLM..."""

    def __init__(self, model: str, base_url: str | None = None, api_key: str | None = None, max_tokens: int = 4096,
                 request_timeout: int = 120):
        self.name = model
        self.max_tokens = max_tokens
        self.request_timeout = request_timeout
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "none")

    def query(self, system, messages):
        resp = _post_json(
            f"{self.base_url}/chat/completions",
            {"authorization": f"Bearer {self.api_key}"},
            {"model": self.name, "max_tokens": self.max_tokens,
             "messages": [{"role": "system", "content": system}, *messages]},
            timeout=self.request_timeout,
        )
        u = resp.get("usage", {})
        return resp["choices"][0]["message"]["content"] or "", _usage(u.get("prompt_tokens"), u.get("completion_tokens"))

    def query_tools(self, system, messages, tools) -> Turn:
        resp = _post_json(
            f"{self.base_url}/chat/completions",
            {"authorization": f"Bearer {self.api_key}"},
            {"model": self.name, "max_tokens": self.max_tokens,
             "messages": to_openai_messages(system, messages), "tools": tool_specs_openai(tools)},
            timeout=self.request_timeout,
        )
        choice = resp["choices"][0]
        text, calls = from_openai_message(choice["message"])
        stop = {"tool_calls": "tool_use", "stop": "end_turn", "length": "max_tokens"}.get(choice.get("finish_reason"),
                                                                                       choice.get("finish_reason") or "")
        if calls:
            stop = "tool_use"
        u = resp.get("usage", {})
        return Turn(text, calls, stop, _usage(u.get("prompt_tokens"), u.get("completion_tokens")),
                    assistant_content(text, calls))


class ScriptedModel:
    """Replays canned replies. For tests and for checking the sandbox without spending tokens.

    Text protocol: replies are strings. Tool protocol: replies are dicts
    {"text": "...", "calls": [("read", {"path": "x"}), ...]}; no calls = final answer.
    """

    def __init__(self, replies: list, summaries: list[str] | None = None):
        self.name = "scripted"
        self.replies = list(replies)
        self.summaries = list(summaries or [])
        self.summary_prompts: list[str] = []
        self.seen: list[list[dict]] = []   # the messages each query_tools call received
        self.systems: list[str] = []        # the system prompt each call received

    def query_tools(self, system, messages, tools) -> Turn:
        self.seen.append(json.loads(json.dumps(messages)))
        self.systems.append(system)
        r = self.replies.pop(0) if self.replies else {"text": "done"}
        calls = [ToolCall(f"toolu_{i}_{len(self.seen)}", n, a) for i, (n, a) in enumerate(r.get("calls", []))]
        return Turn(r.get("text", ""), calls, "tool_use" if calls else "end_turn", _usage(**r.get("usage", {})),
                    assistant_content(r.get("text", ""), calls))

    def query(self, system, messages):
        if not self.replies:
            return "```bash\nsubmit\n```", {}
        return self.replies.pop(0), _usage()

    def summarize(self, prompt: str):
        """Compaction summaries (Milestone 5): canned text, recorded for the tests."""
        self.summary_prompts.append(prompt)
        return (self.summaries.pop(0) if self.summaries else "Summary of earlier steps."), _usage()


class OracleModel:
    """Replays a task's reference solution (tasks/<id>/solution.json) through the real harness.
    Milestone 7: proves every task CAN pass, and lets the benchmark run with no API key.

    Thread-safe and stateless: the reply depends only on the conversation it receives. The first
    user message picks the script (the task itself, or a sub-agent whose instruction contains one
    of the keys in solution["subagents"]); the number of assistant turns so far picks the step.
    `latency` seconds of sleep per call stand in for API time (to measure speedups offline).
    Token usage is estimated as characters / 4, so cost columns are not empty; it is not billed."""

    name = "oracle"

    def __init__(self, solution: dict, latency: float = 0.0):
        self.solution = solution
        self.latency = latency

    def _script(self, first: str) -> list:
        for key, steps in (self.solution.get("subagents") or {}).items():
            if key in first:
                return steps
        return self.solution["steps"]

    def query_tools(self, system, messages, tools) -> Turn:
        if self.latency:
            _sleep(self.latency)
        first = messages[0]["content"] if isinstance(messages[0]["content"], str) else json.dumps(messages[0]["content"])
        script = self._script(first)
        step = sum(1 for m in messages if m["role"] == "assistant")
        r = script[step] if step < len(script) else {"text": "done"}
        calls = [ToolCall(f"toolu_o{step}_{i}", n, a) for i, (n, a) in enumerate(r.get("calls", []))]
        out_chars = len(r.get("text", "")) + len(json.dumps(r.get("calls", [])))
        in_chars = len(system) + len(json.dumps(messages))
        return Turn(r.get("text", ""), calls, "tool_use" if calls else "end_turn",
                    _usage(in_chars // 4, out_chars // 4), assistant_content(r.get("text", ""), calls))


class NullModel:
    """Answers at once without doing anything. Milestone 7: every task must FAIL with it,
    which proves the checks do not pass by accident."""

    name = "null"

    def query_tools(self, system, messages, tools) -> Turn:
        text = "I don't know."
        return Turn(text, [], "end_turn", _usage(), assistant_content(text, []))


def get_model(provider: str, model: str | None, cache: bool = True):
    if provider == "anthropic":
        return AnthropicModel(model or "claude-sonnet-5-5", cache=cache)
    if provider == "openai":
        return OpenAICompatModel(model or "gpt-4.1-mini")
    if provider == "ollama":
        # Local model through Ollama's OpenAI-compatible endpoint: free, offline, no key.
        # Local inference on a laptop is slow, so each request may take up to 10 minutes.
        return OpenAICompatModel(
            model or os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b"),
            base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
            api_key="ollama", request_timeout=600,
        )
    raise ValueError(f"unknown provider {provider!r} (use anthropic, openai or ollama)")
