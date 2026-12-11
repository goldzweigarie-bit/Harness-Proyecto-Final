"""Typed tools (Milestone 3).

A tool = name + description + JSON Schema for its input + a function. The harness
validates every call against the schema before running it; any failure becomes an
error result the model can read and fix, never an exception in the loop.

General tools (read, write, edit, bash) act inside the sandbox, so the Milestone 2
limits apply to them. Enterprise tools live in enterprise.py and run on the host.
"""
from __future__ import annotations

import itertools
import posixpath
from dataclasses import dataclass, field
from typing import Any, Callable

WORKSPACE = "/workspace"
MAX_RESULT_CHARS = 10_000
READ_MAX_LINES = 2_000


@dataclass
class ToolResult:
    content: str
    is_error: bool = False


class ToolError(Exception):
    """Raised inside a tool to return an error result to the model."""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    fn: Callable[..., str]
    # Milestone 6: True if the tool only reads, so several calls of it can run at the same time
    # without one changing what another sees. Tools that write (write, edit, bash) run alone.
    parallel_safe: bool = False


@dataclass
class ToolContext:
    sandbox: Any
    identity: str | None = None
    enterprise: Any = None          # enterprise.EnterpriseData, when the task uses those tools
    cmd_timeout: int = 60
    denials: list[dict] = field(default_factory=list)   # permission refusals, for checks and the trajectory
    # Milestone 4: who is acting, and where tool calls are recorded
    user: str | None = None
    session_id: str | None = None
    audit: Any = None               # audit.AuditLog, or None
    # Milestone 5: results longer than this are cut; bash/read results are saved in full first
    max_result_chars: int = MAX_RESULT_CHARS
    spills: int = 0
    # Milestone 6: concurrent calls work on copies of this context (see concurrency.call_context);
    # they share this counter so two of them never pick the same .nerv/out file name.
    spill_numbers: Any = field(default_factory=lambda: itertools.count(1))
    subagents: list[dict] = field(default_factory=list)   # records of sub-agent runs (delegate tool)


# ---------------------------------------------------------------- validation

_TYPES = {"string": str, "integer": int, "boolean": bool, "object": dict, "array": list}


def validate(schema: dict, value: Any, path: str = "input") -> None:
    """A small JSON Schema subset: type, properties, required, additionalProperties,
    minimum/maximum, minLength. Enough for tool inputs; raises ToolError."""
    t = schema.get("type")
    if t:
        py = _TYPES[t]
        if not isinstance(value, py) or (t == "integer" and isinstance(value, bool)):
            raise ToolError(f"{path} must be {t}, got {type(value).__name__}")
    if t == "object":
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                raise ToolError(f"{path}.{k} is required")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(props))
            if extra:
                raise ToolError(f"{path} has unknown field(s): {', '.join(extra)}")
        for k, v in value.items():
            if k in props:
                validate(props[k], v, f"{path}.{k}")
    if t == "integer":
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolError(f"{path} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolError(f"{path} must be <= {schema['maximum']}")
    if t == "string" and len(value) < schema.get("minLength", 0):
        raise ToolError(f"{path} must not be empty")


def confine(path: str) -> str:
    """Map a path to one relative to /workspace, refusing anything outside it."""
    p = path if path.startswith("/") else posixpath.join(WORKSPACE, path)
    p = posixpath.normpath(p)
    if p == WORKSPACE or not p.startswith(WORKSPACE + "/"):
        raise ToolError(f"path must be a file inside {WORKSPACE}: {path!r}")
    return posixpath.relpath(p, WORKSPACE)


def truncate(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit} chars truncated] ...\n{text[-half:]}"


def _decode(b: bytes) -> str:
    return b.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- general tools

def _read_bytes(ctx: ToolContext, rel: str) -> bytes:
    rc, out, err = ctx.sandbox.run(["cat", "--", rel], timeout=ctx.cmd_timeout)
    if rc != 0:
        raise ToolError(_decode(err).strip() or f"cannot read {rel}")
    return out


def _write_bytes(ctx: ToolContext, rel: str, data: bytes) -> None:
    script = 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"'
    rc, _, err = ctx.sandbox.run(["bash", "-c", script, "write", rel], input=data, timeout=ctx.cmd_timeout)
    if rc != 0:
        raise ToolError(_decode(err).strip() or f"cannot write {rel}")


def tool_read(ctx: ToolContext, path: str, offset: int = 1, limit: int = READ_MAX_LINES) -> str:
    rel = confine(path)
    lines = _decode(_read_bytes(ctx, rel)).splitlines()
    if not lines:
        return f"({rel} is empty)"
    chunk = lines[offset - 1: offset - 1 + limit]
    if not chunk:
        raise ToolError(f"offset {offset} is past the end of {rel} ({len(lines)} lines)")
    width = len(str(offset + len(chunk) - 1))
    body = "\n".join(f"{i:>{width}}  {line}" for i, line in enumerate(chunk, start=offset))
    rest = len(lines) - (offset - 1 + len(chunk))
    return body + (f"\n... {rest} more lines (use offset={offset + len(chunk)})" if rest > 0 else "")


def tool_write(ctx: ToolContext, path: str, content: str) -> str:
    rel = confine(path)
    data = content.encode()
    _write_bytes(ctx, rel, data)
    return f"wrote {len(data)} bytes to {rel}"


def tool_edit(ctx: ToolContext, path: str, old: str, new: str) -> str:
    rel = confine(path)
    text = _decode(_read_bytes(ctx, rel))
    n = text.count(old)
    if n == 0:
        raise ToolError(f"`old` text not found in {rel}; read the file and copy the text exactly")
    if n > 1:
        raise ToolError(f"`old` text occurs {n} times in {rel}; include more surrounding lines so it is unique")
    _write_bytes(ctx, rel, text.replace(old, new, 1).encode())
    return f"edited {rel}: replaced 1 occurrence ({len(old)} -> {len(new)} chars)"


def tool_bash(ctx: ToolContext, command: str, timeout: int | None = None) -> str:
    rc, out = ctx.sandbox.execute(command, timeout=min(timeout or ctx.cmd_timeout, ctx.cmd_timeout))
    result = f"exit code {rc}\n{out}"
    if rc != 0:
        raise ToolError(result)
    return result


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


GENERAL_TOOLS = {
    "read": Tool(
        "read", "Read a text file in /workspace. Returns numbered lines. Use offset/limit for long files.",
        _obj({"path": {"type": "string", "minLength": 1},
              "offset": {"type": "integer", "minimum": 1, "description": "first line, 1-based"},
              "limit": {"type": "integer", "minimum": 1, "maximum": READ_MAX_LINES}}, ["path"]),
        tool_read, parallel_safe=True),
    "write": Tool(
        "write", "Create or overwrite a file in /workspace with the given content. Parent folders are created.",
        _obj({"path": {"type": "string", "minLength": 1}, "content": {"type": "string"}}, ["path", "content"]),
        tool_write),
    "edit": Tool(
        "edit", "Replace one exact occurrence of `old` with `new` in a file. `old` must appear exactly once; "
                "include surrounding lines to make it unique. Read the file first.",
        _obj({"path": {"type": "string", "minLength": 1}, "old": {"type": "string", "minLength": 1},
              "new": {"type": "string"}}, ["path", "old", "new"]),
        tool_edit),
    "bash": Tool(
        "bash", "Run a shell command in /workspace (fresh shell each time; only files persist). "
                "No network. Returns the exit code and combined output.",
        _obj({"command": {"type": "string", "minLength": 1},
              "timeout": {"type": "integer", "minimum": 1, "description": "seconds, capped by the harness"}},
             ["command"]),
        tool_bash),
}


SPILL_TOOLS = {"bash", "read"}
SPILL_DIR = ".nerv/out"


def fit(ctx: ToolContext, name: str, text: str) -> str:
    """Keep a result within ctx.max_result_chars. For sandbox tools the full text is first saved
    to /workspace/.nerv/out/ so nothing is lost: the model sees the head, the tail and the path,
    and can page through the rest with `read` (offset/limit)."""
    limit = ctx.max_result_chars
    if len(text) <= limit:
        return text
    if name in SPILL_TOOLS and ctx.sandbox is not None and not text.startswith(f"[{SPILL_DIR}"):
        ctx.spills += 1
        rel = f"{SPILL_DIR}/{next(ctx.spill_numbers):03d}-{name}.txt"
        try:
            _write_bytes(ctx, rel, text.encode())
            half = max(limit // 2 - 200, 200)
            lines = text.count("\n") + 1
            return (f"{text[:half]}\n\n[... output too long: {len(text)} chars, {lines} lines. The full output is "
                    f"saved in /workspace/{rel}; page through it with read(path, offset, limit) or grep it ...]\n\n"
                    f"{text[-half:]}")
        except ToolError:
            pass   # could not save it: fall back to a plain cut
    return truncate(text, limit)


def run_tool(tools: dict[str, Tool], ctx: ToolContext, name: str, inp: Any) -> ToolResult:
    """Validate and execute one call. Never raises: every failure is a ToolResult(is_error=True)."""
    tool = tools.get(name)
    if tool is None:
        return ToolResult(f"unknown tool {name!r}; available: {', '.join(tools)}", True)
    try:
        validate(tool.input_schema, inp)
        return ToolResult(fit(ctx, name, tool.fn(ctx, **inp)))
    except ToolError as e:
        return ToolResult(fit(ctx, name, str(e)), True)
    except Exception as e:  # a bug or infrastructure failure inside a tool: report, keep the loop alive
        return ToolResult(f"internal error in {name}: {type(e).__name__}: {e}", True)
