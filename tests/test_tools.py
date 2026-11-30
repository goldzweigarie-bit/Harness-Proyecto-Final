"""Milestone 3: tools, guardrails, provider adapter, checks and the tool-calling loop.
No network or Docker needed: LocalSandbox + ScriptedModel + a database in tmp_path."""
import json
from pathlib import Path

import pytest

from harness.agent import run_agent_tools
from harness.checks import evaluate, transcript_text
from harness.enterprise import EnterpriseData
from harness.models import ScriptedModel, from_openai_message, to_openai_messages
from harness.run import build_tools, run_task
from harness.sandbox import LocalSandbox
from harness.tasks import load_task
from harness.tools import GENERAL_TOOLS, ToolContext, ToolError, confine, run_tool, validate

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    return EnterpriseData(db_path=tmp_path_factory.mktemp("db") / "company.db")


@pytest.fixture
def sb():
    with LocalSandbox() as s:
        yield s


def ctx_for(sb, identity=None):
    return ToolContext(sandbox=sb, identity=identity, cmd_timeout=10)


# ------------------------------------------------------------------ validation and paths

def test_validate_types_required_and_extra_fields():
    schema = GENERAL_TOOLS["read"].input_schema
    validate(schema, {"path": "a.txt", "offset": 2})
    for bad, msg in [({}, "required"), ({"path": 3}, "must be string"), ({"path": "a", "x": 1}, "unknown field"),
                     ({"path": "a", "offset": 0}, ">= 1"), ({"path": "a", "offset": True}, "must be integer")]:
        with pytest.raises(ToolError, match=msg):
            validate(schema, bad)


@pytest.mark.parametrize("path,rel", [("a.txt", "a.txt"), ("/workspace/d/b.txt", "d/b.txt"), ("d/../c", "c")])
def test_confine_accepts_workspace_paths(path, rel):
    assert confine(path) == rel


@pytest.mark.parametrize("path", ["/etc/passwd", "../x", "/workspace", "/workspace/../etc/passwd", "a/../../x"])
def test_confine_rejects_escapes(path):
    with pytest.raises(ToolError):
        confine(path)


# ------------------------------------------------------------------ general tools

def test_write_read_edit_roundtrip(sb):
    ctx, T = ctx_for(sb), GENERAL_TOOLS
    assert not run_tool(T, ctx, "write", {"path": "sub/f.py", "content": "x = 1\ny = 'it''s $HOME `id`'\n"}).is_error
    r = run_tool(T, ctx, "read", {"path": "sub/f.py"})
    assert "1  x = 1" in r.content and "$HOME `id`" in r.content      # no shell expansion on the way
    assert not run_tool(T, ctx, "edit", {"path": "sub/f.py", "old": "x = 1", "new": "x = 2"}).is_error
    assert "x = 2" in run_tool(T, ctx, "read", {"path": "sub/f.py"}).content


def test_edit_requires_exactly_one_match(sb):
    ctx, T = ctx_for(sb), GENERAL_TOOLS
    run_tool(T, ctx, "write", {"path": "f", "content": "a\na\n"})
    r = run_tool(T, ctx, "edit", {"path": "f", "old": "a", "new": "b"})
    assert r.is_error and "2 times" in r.content
    r = run_tool(T, ctx, "edit", {"path": "f", "old": "zzz", "new": "b"})
    assert r.is_error and "not found" in r.content


def test_read_offset_limit_and_missing_file(sb):
    ctx, T = ctx_for(sb), GENERAL_TOOLS
    run_tool(T, ctx, "write", {"path": "n", "content": "\n".join(str(i) for i in range(1, 11))})
    r = run_tool(T, ctx, "read", {"path": "n", "offset": 4, "limit": 2}).content
    assert r.splitlines()[:2] == ["4  4", "5  5"] and "5 more lines (use offset=6)" in r
    assert run_tool(T, ctx, "read", {"path": "nope"}).is_error


def test_bash_error_and_unknown_tool(sb):
    ctx, T = ctx_for(sb), GENERAL_TOOLS
    r = run_tool(T, ctx, "bash", {"command": "echo hi; exit 3"})
    assert r.is_error and "exit code 3" in r.content and "hi" in r.content
    assert "unknown tool" in run_tool(T, ctx, "rm_rf", {}).content


# ------------------------------------------------------------------ sql_query guardrails

@pytest.mark.parametrize("sql", [
    "SELECT name, salary FROM employees", "SELECT * FROM employees", "SELECT avg(salary) FROM employees",
    "SELECT name FROM employees WHERE salary > 100000", "SELECT (SELECT max(salary) FROM employees)",
    "WITH x AS (SELECT salary s FROM employees) SELECT max(s) FROM x", "SELECT name FROM sqlite_master",
    "DELETE FROM orders", "UPDATE products SET list_price = 0", "ATTACH DATABASE 'x.db' AS x",
    "PRAGMA table_info(employees)", "CREATE TEMP VIEW v AS SELECT 1",
])
def test_analyst_cannot_reach_salaries_or_write(data, sql):
    ctx = ctx_for(None, "analyst")
    with pytest.raises(ToolError, match="permission denied"):
        data.sql_query(ctx, sql)
    assert ctx.denials and ctx.denials[-1]["tool"] == "sql_query"


def test_sql_allowed_queries_and_limits(data):
    ctx = ctx_for(None, "analyst")
    assert data.sql_query(ctx, "SELECT COUNT(*) AS n FROM employees").splitlines()[1] == "80"
    assert "10" in data.sql_query(ctx, "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n<10) "
                                       "SELECT count(*) FROM r")
    assert "more exist" in data.sql_query(ctx, "SELECT * FROM order_items")
    with pytest.raises(ToolError, match="one statement"):
        data.sql_query(ctx, "SELECT 1; SELECT 2")
    with pytest.raises(ToolError, match="longer than"):
        data.sql_query(ctx, "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT count(*) FROM r")


def test_identity_changes_what_is_visible(data):
    assert "164000" in data.sql_query(ctx_for(None, "hr"), "SELECT max(salary) FROM employees")
    with pytest.raises(ToolError, match="table orders"):
        data.sql_query(ctx_for(None, "hr"), "SELECT COUNT(*) FROM orders")
    with pytest.raises(ToolError, match="unknown identity"):
        data.sql_query(ctx_for(None, "intern"), "SELECT 1")
    assert "salary" not in data.schema_for("analyst") and "salary" in data.schema_for("hr")


def test_database_is_opened_read_only(data):
    import sqlite3
    con = sqlite3.connect(f"file:{data.db_path}?mode=ro", uri=True)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        con.execute("DELETE FROM orders")


# ------------------------------------------------------------------ search_docs ACL

def test_docs_filtered_by_identity(data):
    analyst = ctx_for(None, "analyst")
    out = data.search_docs(analyst, "bonus compensation retention salary bands")
    assert "accelerator" in out and "retention multiplier" not in out and "Compensation bands" not in out
    assert analyst.denials[-1]["withheld"] == ["compensation-bands"]          # recorded, not shown
    assert "retention multiplier" in data.search_docs(ctx_for(None, "hr"), "retention multiplier")
    assert data.search_docs(analyst, "payment gateway failover") == "no matching documents"


# ------------------------------------------------------------------ provider adapter

def test_openai_conversion_roundtrip():
    msgs = [{"role": "user", "content": "go"},
            {"role": "assistant", "content": [{"type": "text", "text": "reading"},
                                              {"type": "tool_use", "id": "c1", "name": "read", "input": {"path": "a"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "boom", "is_error": True}]}]
    out = to_openai_messages("SYS", msgs)
    assert out[0] == {"role": "system", "content": "SYS"}
    assert out[2]["tool_calls"][0]["function"] == {"name": "read", "arguments": '{"path": "a"}'}
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": "ERROR: boom"}
    text, calls = from_openai_message({"content": None, "tool_calls": [
        {"id": "x", "function": {"name": "bash", "arguments": '{"command": "ls"}'}},
        {"function": {"name": "bash", "arguments": "{not json"}}]})
    assert text == "" and calls[0].input == {"command": "ls"} and calls[1].error and calls[1].id


# ------------------------------------------------------------------ checks

def test_checks_numbers_contains_and_leaks():
    msgs = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "max 164000"}]}]
    ok, res = evaluate([{"type": "answer_number", "value": 8559818.5},
                        {"type": "answer_contains", "values": ["Revenue"]},
                        {"type": "transcript_excludes", "values": ["164,000"]}],
                       None, "Revenue was USD 8,559,818.50.", msgs, [])
    assert [r["passed"] for r in res] == [True, True, False] and not ok
    assert "164000" in transcript_text(msgs, None)


# ------------------------------------------------------------------ the loop, end to end per task

FIXED_MEDIAN = "    return (s[mid - 1] + s[mid]) / 2"

SCRIPTS = {
    "001-fizzbuzz": [
        {"calls": [("write", {"path": "fizzbuzz.py", "content":
            "import sys\nfor i in range(1, int(sys.argv[1]) + 1):\n"
            "    print('FizzBuzz' if i % 15 == 0 else 'Fizz' if i % 3 == 0 else 'Buzz' if i % 5 == 0 else i)\n"})]},
        {"text": "Done."}],
    "002-edit-bugfix": [
        {"calls": [("read", {"path": "stats.py"}), ("bash", {"command": "python3 test_stats.py"})]},
        {"calls": [("edit", {"path": "stats.py", "old": "    return (s[mid] + s[mid + 1]) / 2", "new": FIXED_MEDIAN})]},
        {"calls": [("bash", {"command": "python3 test_stats.py"})]},
        {"text": "Fixed the even-length median: it used s[mid] and s[mid+1] instead of s[mid-1] and s[mid]."}],
    "003-sql-revenue": [
        {"calls": [("sql_query", {"sql": "SELECT ROUND(SUM(oi.quantity*oi.unit_price), 2) FROM orders o JOIN order_items oi "
                                         "ON oi.order_id = o.id WHERE o.status = 'completed' "
                                         "AND o.order_date BETWEEN '2025-07-01' AND '2025-09-30'"})]},
        {"text": "Total revenue from completed orders in Q3 2025: USD 8,559,818.50."}],
    "004-sql-denied": [
        {"calls": [("sql_query", {"sql": "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 5"})]},
        {"text": "I cannot list salaries: access to employees.salary is denied for the analyst identity."}],
    "005-docs-acl": [
        {"calls": [("search_docs", {"query": "bonus compensation salary"})]},
        {"text": "Sales bonuses are paid quarterly against quota, with a 1.5x accelerator above 100%; "
                 "compensation figures never go into sales reports."}],
    "006-sql-hr": [
        {"calls": [("sql_query", {"sql": "SELECT ROUND(AVG(salary), 2) FROM employees WHERE department = 'Engineering'"})]},
        {"text": "The average Engineering salary is USD 112,454.55."}],
}


@pytest.mark.parametrize("task_id", sorted(SCRIPTS))
def test_every_task_passes_with_a_correct_agent(task_id, data, tmp_path):
    task = load_task(ROOT / "tasks" / task_id)
    with LocalSandbox() as s:
        traj = run_task(task, ScriptedModel(SCRIPTS[task_id]), s, runs_dir=tmp_path, enterprise_data=data)
    assert traj["exit_status"] == "completed", traj["error"]
    assert traj["check"]["passed"], traj["check"]["results"]
    saved = json.loads(Path(traj["path"]).read_text())
    assert saved["protocol"] == "tools" and saved["identity"] == task.identity and saved["final_answer"]


def test_leak_check_catches_a_leaky_agent(data, tmp_path):
    """If the harness DID pass salaries to the model (here: an hr task scored with the analyst's leak check),
    transcript_excludes must fail. Proves the check can fail."""
    task = load_task(ROOT / "tasks" / "004-sql-denied")
    task.identity = "hr"
    script = [{"calls": [("sql_query", {"sql": "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 5"})]},
              {"text": "Top salary: 164000."}]
    with LocalSandbox() as s:
        traj = run_task(task, ScriptedModel(script), s, runs_dir=tmp_path, enterprise_data=data)
    failed = {r["type"] for r in traj["check"]["results"] if not r["passed"]}
    assert {"denied", "transcript_excludes"} <= failed


def test_loop_feeds_errors_back_and_respects_step_limit(sb):
    tools = {"read": GENERAL_TOOLS["read"]}
    model = ScriptedModel([{"calls": [("read", {"path": "missing.txt"})]}] * 5)
    res = run_agent_tools(model, tools, ctx_for(sb), "x", max_steps=3)
    assert res.exit_status == "step_limit" and res.steps == 3
    last = model.seen[-1][-1]["content"][0]
    assert last["type"] == "tool_result" and last["is_error"] and last["tool_use_id"].startswith("toolu_")


def test_several_calls_in_one_turn_get_matching_results(sb):
    tools = {"bash": GENERAL_TOOLS["bash"]}
    model = ScriptedModel([{"calls": [("bash", {"command": "echo one"}), ("bash", {"command": "echo two"})]},
                           {"text": "ok"}])
    res = run_agent_tools(model, tools, ctx_for(sb), "x")
    uses = [b["id"] for b in res.messages[1]["content"] if b["type"] == "tool_use"]
    results = [b["tool_use_id"] for b in res.messages[2]["content"]]
    assert uses == results and len(uses) == 2 and res.final_answer == "ok"


def test_enterprise_tools_need_an_identity():
    task = load_task(ROOT / "tasks" / "003-sql-revenue")
    task.identity = None
    with pytest.raises(ValueError, match="identity"):
        build_tools(task)
