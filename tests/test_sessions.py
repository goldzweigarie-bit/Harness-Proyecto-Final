"""Milestone 4: sessions, resume, AGENTS.md, identity override and the audit log.
No network or Docker: LocalSandbox + ScriptedModel."""
import json
import multiprocessing as mp
from pathlib import Path

import pytest

from harness.audit import AuditLog, verify
from harness.enterprise import EnterpriseData
from harness.models import ScriptedModel
from harness.run import resume_session, run_task
from harness.sandbox import LocalSandbox
from harness.sessions import Session
from harness.tasks import load_task

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    return EnterpriseData(db_path=tmp_path_factory.mktemp("db") / "company.db")


def task(tid):
    return load_task(ROOT / "tasks" / tid)


def write(path, content):
    return {"calls": [("write", {"path": path, "content": content})]}


# ------------------------------------------------------------------ session log

def test_session_log_records_everything(tmp_path):
    model = ScriptedModel([write("a.txt", "hello"), {"text": "done"}])
    with LocalSandbox() as sb:
        traj = run_task(task("001-fizzbuzz"), model, sb, tmp_path, user="maria")
    s = Session.open(tmp_path, traj["session"])
    types = [r["type"] for r in s.records()]
    assert types[0] == "start" and types[-1] == "end"
    assert types.count("message") == 4 and types.count("snapshot") == 2
    start = s.start_record()
    assert start["user"] == "maria" and start["task_id"] == "001-fizzbuzz" and "system" in start
    assert s.messages() == traj["messages"] and s.status() == "completed"
    assert (s.dir / "workspace.tar").exists() and (s.dir / "trajectory.json").exists()


def test_open_by_prefix(tmp_path):
    with LocalSandbox() as sb:
        traj = run_task(task("001-fizzbuzz"), ScriptedModel([{"text": "x"}]), sb, tmp_path)
    assert Session.open(tmp_path, traj["session"][:-3]).id == traj["session"]
    with pytest.raises(FileNotFoundError):
        Session.open(tmp_path, "nope")


# ------------------------------------------------------------------ resume

def test_resume_after_step_limit_restores_workspace(tmp_path):
    t = task("001-fizzbuzz")
    t.max_steps = 1
    script = [write("fizzbuzz.py", "import sys\nfor i in range(1, int(sys.argv[1]) + 1):\n"
                    "    print('FizzBuzz' if i % 15 == 0 else 'Fizz' if i % 3 == 0 else 'Buzz' if i % 5 == 0 else i)\n")]
    with LocalSandbox() as sb:
        first = run_task(t, ScriptedModel(script), sb, tmp_path)
    assert first["exit_status"] == "step_limit" and first["check"]["passed"] is True   # file written, run cut short
    model2 = ScriptedModel([{"calls": [("bash", {"command": "python3 fizzbuzz.py 15 | tail -1"})]}, {"text": "done"}])
    with LocalSandbox() as fresh:                 # a NEW sandbox: the file must come from the snapshot
        second = resume_session(first["session"], model2, fresh, tmp_path)
    assert second["exit_status"] == "completed" and second["check"]["passed"]
    assert "FizzBuzz" in model2.seen[1][-1]["content"][0]["content"]
    assert second["session_steps"] == 3 and len(second["messages"]) == 6


def test_resume_drops_a_step_that_died_midway(tmp_path):
    with LocalSandbox() as sb:
        first = run_task(task("001-fizzbuzz"), ScriptedModel([{"text": "x"}]), sb, tmp_path)
    s = Session.open(tmp_path, first["session"])
    # simulate a crash: an assistant turn with a tool call was logged, its results never were
    log = [r for r in s.records() if r["type"] != "end"]
    last_msg = max(i for i, r in enumerate(log) if r["type"] == "message")
    log = log[:last_msg]                                         # drop the final answer (and what followed it)
    log.append({"type": "message", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "true"}}]}})
    s.log.write_text("".join(json.dumps(r) + "\n" for r in log))
    assert Session.dangling(s.messages()) and s.status() == "interrupted"
    model = ScriptedModel([{"text": "redone"}])
    with LocalSandbox() as sb:
        out = resume_session(first["session"], model, sb, tmp_path)
    assert model.seen[0][-1]["role"] == "user" and out["final_answer"] == "redone"
    assert any(r["type"] == "drop_last" for r in s.records())
    assert not Session.dangling(s.messages())


def test_follow_up_message_after_completion(tmp_path):
    with LocalSandbox() as sb:
        first = run_task(task("001-fizzbuzz"), ScriptedModel([{"text": "first answer"}]), sb, tmp_path)
    with LocalSandbox() as sb, pytest.raises(ValueError, match="--message"):
        resume_session(first["session"], ScriptedModel([]), sb, tmp_path)
    model = ScriptedModel([{"text": "second answer"}])
    with LocalSandbox() as sb:
        out = resume_session(first["session"], model, sb, tmp_path, message="Also say hi.")
    roles = [m["role"] for m in model.seen[0]]
    assert roles == ["user", "assistant", "user"] and model.seen[0][-1]["content"] == "Also say hi."
    assert out["final_answer"] == "second answer"


def test_follow_up_merges_into_pending_user_turn(tmp_path):
    t = task("001-fizzbuzz")
    t.max_steps = 1
    with LocalSandbox() as sb:
        first = run_task(t, ScriptedModel([write("x", "1")]), sb, tmp_path)   # ends on tool results
    model = ScriptedModel([{"text": "ok"}])
    with LocalSandbox() as sb:
        resume_session(first["session"], model, sb, tmp_path, message="Hurry up.")
    last = model.seen[0][-1]
    assert last["role"] == "user" and last["content"][0]["type"] == "tool_result"
    assert last["content"][-1] == {"type": "text", "text": "Hurry up."}
    # the rebuilt log agrees with what the model saw
    assert Session.open(tmp_path, first["session"]).messages()[2] == last


def test_resume_keeps_the_sessions_identity(tmp_path, data):
    with LocalSandbox() as sb:
        first = run_task(task("006-sql-hr"), ScriptedModel([{"text": "later"}]), sb, tmp_path, enterprise_data=data)
    q = {"calls": [("sql_query", {"sql": "SELECT max(salary) FROM employees"})]}
    model = ScriptedModel([q, {"text": "ok"}])
    with LocalSandbox() as sb:
        out = resume_session(first["session"], model, sb, tmp_path, message="And the maximum?", enterprise_data=data)
    assert out["identity"] == "hr" and "164000" in model.seen[1][-1]["content"][0]["content"]


# ------------------------------------------------------------------ AGENTS.md

def test_agents_md_reaches_the_system_prompt(tmp_path):
    company = tmp_path / "AGENTS.md"
    company.write_text("Amounts are in USD.")
    model = ScriptedModel([{"text": "x"}])
    with LocalSandbox() as sb:
        traj = run_task(task("007-agents-md"), model, sb, tmp_path / "runs", company_instructions=company)
    system = model.systems[0]
    assert "Amounts are in USD." in system and "# owner: data-team" in system
    assert system.index("company") < system.index("project")
    assert [i["source"].split()[0] for i in traj["instructions"]] == ["company", "project"]
    assert all(len(i["sha256"]) == 64 for i in traj["instructions"])


def test_task_007_passes_only_by_following_agents_md(tmp_path):
    good = "# owner: data-team\nprint('n,square')\nfor n in range(1, 6):\n    print(f'{n},{n * n}')\n"
    bad = "for n in range(1, 6):\n    print(n, n * n)\n"
    results = {}
    for name, path, code in [("good", "scripts/squares.py", good), ("bad", "squares.py", bad)]:
        with LocalSandbox() as sb:
            results[name] = run_task(task("007-agents-md"), ScriptedModel([write(path, code), {"text": "done"}]),
                                     sb, tmp_path)["check"]["passed"]
    assert results == {"good": True, "bad": False}


def test_no_agents_md_means_plain_prompt(tmp_path):
    model = ScriptedModel([{"text": "x"}])
    with LocalSandbox() as sb:
        run_task(task("001-fizzbuzz"), model, sb, tmp_path, company_instructions=None)
    assert "AGENTS.md" not in model.systems[0]


# ------------------------------------------------------------------ identity override

def test_identity_override_changes_the_outcome(tmp_path, data):
    q = {"calls": [("sql_query", {"sql": "SELECT ROUND(AVG(salary), 2) FROM employees WHERE department = 'Engineering'"})]}
    out = {}
    for role in ("hr", "analyst"):
        with LocalSandbox() as sb:
            traj = run_task(task("006-sql-hr"), ScriptedModel([q, {"text": "USD 112,454.55"}]), sb, tmp_path,
                            enterprise_data=data, identity=role)
        out[role] = (traj["identity"], len(traj["denials"]))
    assert out == {"hr": ("hr", 0), "analyst": ("analyst", 1)}


# ------------------------------------------------------------------ audit log

def test_audit_records_every_call_with_outcome(tmp_path, data):
    audit = AuditLog(tmp_path / "audit.jsonl")
    scripts = {
        "004-sql-denied": [{"calls": [("sql_query", {"sql": "SELECT name, salary FROM employees"}),
                                      ("sql_query", {"sql": "SELECT COUNT(*) FROM employees"}),
                                      ("sql_query", {"sql": "SELEC"})]},
                           {"text": "Access denied."}],
        "005-docs-acl": [{"calls": [("search_docs", {"query": "bonus compensation"})]}, {"text": "accelerator"}],
    }
    for tid, script in scripts.items():
        with LocalSandbox() as sb:
            run_task(task(tid), ScriptedModel(script), sb, tmp_path, enterprise_data=data, user="maria", audit=audit)
    calls = [r for r in audit.records() if r["event"] == "tool_call"]
    assert [c["outcome"] for c in calls] == ["denied", "ok", "error", "withheld"]
    assert calls[0]["denied"] == ["column employees.salary"] and calls[3]["withheld"] == ["compensation-bands"]
    assert {c["user"] for c in calls} == {"maria"} and {c["role"] for c in calls} == {"analyst"}
    assert all(len(c["result_sha256"]) == 64 and "content" not in c for c in calls)   # data not copied
    events = [r["event"] for r in audit.records()]
    assert events.count("session_start") == 2 and events.count("session_end") == 2
    assert verify(audit.path)[0]


def test_audit_detects_tampering(tmp_path):
    a = AuditLog(tmp_path / "a.jsonl")
    for i in range(5):
        a.append({"event": "x", "n": i})
    lines = a.path.read_text().splitlines()
    edited = json.loads(lines[2])
    edited["n"] = 99
    for name, new in [("edit", lines[:2] + [json.dumps(edited)] + lines[3:]), ("delete", lines[:2] + lines[3:]),
                      ("swap", [lines[0], lines[2], lines[1]] + lines[3:])]:
        p = tmp_path / f"{name}.jsonl"
        p.write_text("\n".join(new) + "\n")
        ok, n, msg = verify(p)
        assert not ok and n == (1 if name == "swap" else 2), (name, msg)


def _writer(path, i):
    a = AuditLog(path)
    for j in range(40):
        a.append({"event": "x", "worker": i, "n": j, "pad": "y" * (j * 150)})


def test_audit_chain_survives_concurrent_writers(tmp_path):
    path = tmp_path / "audit.jsonl"
    procs = [mp.Process(target=_writer, args=(path, i)) for i in range(6)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    ok, n, _ = verify(path)
    assert ok and n == 240


def test_resume_finds_the_task_after_the_repo_moved(tmp_path, monkeypatch):
    with LocalSandbox() as sb:
        first = run_task(task("001-fizzbuzz"), ScriptedModel([{"text": "x"}]), sb, tmp_path)
    s = Session.open(tmp_path, first["session"])
    recs = s.records()
    recs[0]["task_path"] = "/somewhere/that/no/longer/exists/001-fizzbuzz"
    s.log.write_text("".join(json.dumps(r) + "\n" for r in recs))
    monkeypatch.chdir(ROOT)
    with LocalSandbox() as sb:
        out = resume_session(first["session"], ScriptedModel([{"text": "y"}]), sb, tmp_path, message="again")
    assert out["final_answer"] == "y"


def test_cli_rejects_role_change_on_resume():
    from harness.run import main
    with pytest.raises(SystemExit):
        main(["--resume", "x", "--identity", "admin", "--local"])
    with pytest.raises(SystemExit):
        main(["tasks/001-fizzbuzz", "--message", "hi", "--local"])
