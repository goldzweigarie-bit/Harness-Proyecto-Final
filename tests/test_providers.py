"""Streaming OpenAI-compatible providers and the NVIDIA preset, against a local SSE server."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from harness.models import NVIDIA_MODEL, get_model, read_sse
from harness.run import main
from harness.sessions import Session

ROOT = Path(__file__).resolve().parents[1]


def sse(*chunks) -> list[bytes]:
    return [f"data: {json.dumps(c)}\n".encode() for c in chunks] + [b"data: [DONE]\n"]


def delta(**d):
    return {"choices": [{"index": 0, "delta": d, "finish_reason": None}]}


# ------------------------------------------------------------------ the SSE parser

def test_read_sse_assembles_reasoning_text_and_fragmented_tool_calls():
    seen = []
    out = read_sse(sse(
        delta(reasoning_content="Let me "), delta(reasoning_content="count."),
        delta(content="Checking "), delta(content="the log."),
        delta(tool_calls=[{"index": 0, "id": "call_a", "type": "function",
                           "function": {"name": "bash", "arguments": '{"comm'}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": 'and": "wc -l x"}'}}]),
        delta(tool_calls=[{"index": 1, "id": "call_b", "function": {"name": "read", "arguments": '{"path": "x"}'}}]),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 40}},
    ), on_delta=lambda kind, text: seen.append(kind))
    assert out["reasoning"] == "Let me count." and out["message"]["content"] == "Checking the log."
    calls = out["message"]["tool_calls"]
    assert [c["id"] for c in calls] == ["call_a", "call_b"]
    assert json.loads(calls[0]["function"]["arguments"]) == {"command": "wc -l x"}
    assert out["finish_reason"] == "tool_calls" and out["usage"]["prompt_tokens"] == 900
    assert seen == ["reasoning", "reasoning", "content", "content"]


def test_read_sse_ignores_comments_and_accepts_reasoning_key():
    out = read_sse([b": keep-alive\n", b"\n"] + sse(delta(reasoning="hmm"), delta(content="ok")))
    assert out["reasoning"] == "hmm" and out["message"]["content"] == "ok" and out["message"]["tool_calls"] == []


def test_read_sse_raises_on_error_chunk():
    with pytest.raises(RuntimeError, match="error in stream"):
        read_sse(sse({"error": {"message": "overloaded"}}))


# ------------------------------------------------------------------ the nvidia preset, end to end

class FakeNim(BaseHTTPRequestHandler):
    requests: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        FakeNim.requests.append({"auth": self.headers.get("authorization"), "body": body})
        done = any(m["role"] == "tool" for m in body["messages"])
        if not done:
            chunks = sse(delta(reasoning_content="I should query the database."),
                         delta(tool_calls=[{"index": 0, "id": "call_1", "type": "function", "function": {
                             "name": "sql_query",
                             "arguments": json.dumps({"sql": "SELECT ROUND(AVG(salary),2) FROM employees "
                                                             "WHERE department='Engineering'"})}}]),
                         {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
                         {"choices": [], "usage": {"prompt_tokens": 1200, "completion_tokens": 30}})
        else:
            chunks = sse(delta(reasoning_content="The result is 112454.55."),
                         delta(content="The average Engineering salary is USD 112,454.55."),
                         {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                         {"choices": [], "usage": {"prompt_tokens": 1400, "completion_tokens": 20}})
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for c in chunks:
            self.wfile.write(c)
            self.wfile.flush()

    def log_message(self, *a):
        pass


@pytest.fixture
def nim(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), FakeNim)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeNim.requests = []
    monkeypatch.setenv("NVIDIA_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield server
    server.shutdown()


def test_nvidia_run_end_to_end(nim, tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    rc = main(["tasks/006-sql-hr", "--provider", "nvidia", "--local", "--runs", str(tmp_path)])
    assert rc == 0
    first, second = FakeNim.requests
    b = first["body"]
    assert first["auth"] == "Bearer nvapi-test" and b["model"] == NVIDIA_MODEL
    assert b["stream"] is True and b["stream_options"] == {"include_usage": True}
    assert b["chat_template_kwargs"] == {"enable_thinking": True} and b["reasoning_budget"] == 16384
    assert b["temperature"] == 1.0 and b["top_p"] == 0.95 and b["max_tokens"] == 16384
    assert [t["function"]["name"] for t in b["tools"]] == ["sql_query"]
    # the reasoning trace is recorded, but never sent back to the model
    assert "I should query" not in json.dumps(second["body"]["messages"])
    traj = json.loads(next(tmp_path.glob("*/trajectory.json")).read_text())
    assert traj["check"]["passed"] and traj["reasoning_chars"] > 0 and traj["prompt_tokens"] == [1200, 1400]
    s = Session.open(tmp_path, traj["session"])
    assert [r["text"] for r in s.records() if r["type"] == "reasoning"] == [
        "I should query the database.", "The result is 112454.55."]


def test_nvidia_flags_and_missing_key(nim, monkeypatch):
    m = get_model("nvidia", None, thinking=False, reasoning_budget=2048, temperature=0.6)
    assert m.extra_body == {"chat_template_kwargs": {"enable_thinking": False}, "reasoning_budget": 2048}
    assert m.temperature == 0.6 and m.top_p == 0.95
    monkeypatch.delenv("NVIDIA_API_KEY")
    with pytest.raises(ValueError, match="NVIDIA_API_KEY"):
        get_model("nvidia", None)


def test_leak_check_covers_reasoning(tmp_path):
    """A secret that appears only in the reasoning trace still fails transcript_excludes."""
    from harness.models import ScriptedModel, Turn, assistant_content, _usage
    from harness.run import run_task
    from harness.sandbox import LocalSandbox
    from harness.tasks import load_task

    class Thinker(ScriptedModel):
        def query_tools(self, system, messages, tools):
            t = super().query_tools(system, messages, tools)
            return Turn(t.text, t.calls, t.stop_reason, t.usage, t.content, reasoning="salary 164000 maybe?")

    task = load_task(ROOT / "tasks" / "004-sql-denied")
    task.checks = [{"type": "transcript_excludes", "values": ["164000"]}]
    with LocalSandbox() as sb:
        traj = run_task(task, Thinker([{"text": "Access denied."}]), sb, tmp_path)
    assert not traj["check"]["passed"]
