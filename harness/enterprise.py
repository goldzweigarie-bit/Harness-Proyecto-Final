"""Enterprise tools (Milestone 3): governed SQL and access-controlled document search.

Both run on the HOST, inside the harness process. The database and the documents are
never copied into the sandbox: if they were, the agent could open them with `bash` and
skip every check. The tool is the only way in, so the guardrail holds.

sql_query guardrails, in the order a query meets them:
  1. read-only connection (SQLite URI mode=ro)
  2. exactly one statement (sqlite3 refuses to compile two)
  3. an authorizer callback, consulted by SQLite while it COMPILES the statement:
     only SELECT/READ/FUNCTION/RECURSIVE actions are allowed, and every column read is
     checked against the identity's policy. Views, subqueries, CTEs and SELECT * all
     resolve to base-table columns there, so none of them can route around the check.
  4. a time limit (progress handler) and a row limit
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import datagen
from .tools import Tool, ToolContext, ToolError

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
MAX_ROWS = 200
QUERY_SECONDS = 5.0
ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


@dataclass
class Doc:
    id: str
    title: str
    acl: frozenset[str]
    body: str


def _load_docs(folder: Path) -> list[Doc]:
    docs = []
    for f in sorted(folder.glob("*.md")):
        m = re.match(r"---\n(.*?)\n---\n(.*)", f.read_text(), re.DOTALL)
        if not m:
            continue
        meta = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
        acl = frozenset(a.strip() for a in meta.get("acl", "").split(",") if a.strip())
        docs.append(Doc(f.stem, meta.get("title", f.stem).strip(), acl, m.group(2).strip()))
    return docs


class EnterpriseData:
    def __init__(self, db_path: Path | None = None, policy_path: Path | None = None, docs_dir: Path | None = None):
        self.db_path = datagen.ensure(Path(db_path or DATA_DIR / "company.db"))
        self.policy = json.loads(Path(policy_path or DATA_DIR / "policy.json").read_text())["identities"]
        self.docs = _load_docs(Path(docs_dir or DATA_DIR / "docs"))
        con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        # Real tables, plus SQLite's own schema tables: everything else a query "reads" is a CTE
        # or subquery name, whose rows come from base tables that the authorizer checks anyway.
        self.tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")} | {"sqlite_master", "sqlite_schema",
                                                                                     "sqlite_temp_master", "sqlite_temp_schema"}
        con.close()

    # ------------------------------------------------------------ policy
    def grants(self, identity: str | None) -> dict[str, set[str] | str]:
        if identity not in self.policy:
            raise ToolError(f"no identity or unknown identity {identity!r}; this run may not use enterprise data")
        return {t: (c if c == "*" else set(c)) for t, c in self.policy[identity]["tables"].items()}

    def schema_for(self, identity: str) -> str:
        """The tables and columns this identity may read, for the tool description."""
        con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            lines = []
            for table, cols in self.grants(identity).items():
                all_cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
                shown = all_cols if cols == "*" else [c for c in all_cols if c in cols]
                lines.append(f"{table}({', '.join(shown)})")
            return "\n".join(lines)
        finally:
            con.close()

    # ------------------------------------------------------------ sql_query
    def sql_query(self, ctx: ToolContext, sql: str) -> str:
        grants = self.grants(ctx.identity)
        denied: list[str] = []

        def authorizer(action, arg1, arg2, dbname, source):
            if action not in ALLOWED_ACTIONS:
                denied.append(f"operation not allowed (only SELECT queries): action code {action}")
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ:
                table, column = arg1, arg2
                if table not in self.tables:      # a CTE name such as WITH RECURSIVE r(...)
                    return sqlite3.SQLITE_OK
                cols = grants.get(table)
                if cols is None:
                    denied.append(f"table {table}")
                    return sqlite3.SQLITE_DENY
                if cols != "*" and column and column not in cols:
                    denied.append(f"column {table}.{column}")
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        deadline = time.monotonic() + QUERY_SECONDS
        try:
            con.set_authorizer(authorizer)
            con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
            try:
                cur = con.execute(sql)
                rows = cur.fetchmany(MAX_ROWS + 1)
            except sqlite3.DatabaseError as e:
                if denied:
                    what = "; ".join(dict.fromkeys(denied))
                    ctx.denials.append({"tool": "sql_query", "identity": ctx.identity, "denied": sorted(set(denied)), "sql": sql})
                    raise ToolError(f"permission denied for identity {ctx.identity!r}: {what}. "
                                    f"You may read only:\n{self.schema_for(ctx.identity)}") from None
                if "interrupted" in str(e):
                    raise ToolError(f"query stopped: longer than {QUERY_SECONDS:g} s") from None
                raise ToolError(f"SQL error: {e}") from None
            except sqlite3.ProgrammingError as e:   # e.g. two statements
                raise ToolError(f"SQL error: {e}") from None
            if cur.description is None:
                raise ToolError("not a query: only SELECT statements return rows")
            header = [d[0] for d in cur.description]
            more = len(rows) > MAX_ROWS
            rows = rows[:MAX_ROWS]
            out = [" | ".join(header)] + [" | ".join("NULL" if v is None else str(v) for v in r) for r in rows]
            note = f"\n({MAX_ROWS} rows shown; more exist: aggregate or add LIMIT)" if more else f"\n({len(rows)} rows)"
            return "\n".join(out) + note
        finally:
            con.close()

    # ------------------------------------------------------------ search_docs
    def visible_docs(self, identity: str | None) -> list[Doc]:
        self.grants(identity)  # validates the identity
        return [d for d in self.docs if identity in d.acl]

    def search_docs(self, ctx: ToolContext, query: str, limit: int = 3) -> str:
        terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
        if not terms:
            raise ToolError("query needs at least one word of 3+ letters")

        def score(d: Doc) -> int:
            title, body = d.title.lower(), d.body.lower()
            return sum(3 * title.count(t) + body.count(t) for t in terms)

        visible = self.visible_docs(ctx.identity)
        hits = sorted((d for d in visible if score(d) > 0), key=lambda d: (-score(d), d.id))[:limit]
        # Record (for the audit trail only, never for the model) which documents were withheld.
        hidden = [d.id for d in self.docs if d not in visible and score(d) > 0]
        if hidden:
            ctx.denials.append({"tool": "search_docs", "identity": ctx.identity, "withheld": hidden, "query": query})
        if not hits:
            return "no matching documents"
        return "\n\n".join(f"## {d.title}  (id: {d.id})\n{d.body}" for d in hits)


def enterprise_tools(data: EnterpriseData, identity: str) -> dict[str, Tool]:
    schema = data.schema_for(identity)
    return {
        "sql_query": Tool(
            "sql_query",
            "Run ONE read-only SQL SELECT (SQLite dialect) on the company database, as identity "
            f"'{identity}'. Columns you are not authorized to read are refused. Up to {MAX_ROWS} rows, "
            f"{QUERY_SECONDS:g} s limit. Tables and columns you may read:\n{schema}",
            {"type": "object", "properties": {"sql": {"type": "string", "minLength": 1}},
             "required": ["sql"], "additionalProperties": False},
            lambda ctx, sql: data.sql_query(ctx, sql), parallel_safe=True),
        "search_docs": Tool(
            "search_docs",
            f"Keyword search over company documents that identity '{identity}' may read. "
            "Returns the best matches with their full text.",
            {"type": "object", "properties": {"query": {"type": "string", "minLength": 1},
                                              "limit": {"type": "integer", "minimum": 1, "maximum": 5}},
             "required": ["query"], "additionalProperties": False},
            lambda ctx, query, limit=3: data.search_docs(ctx, query, limit), parallel_safe=True),
    }
