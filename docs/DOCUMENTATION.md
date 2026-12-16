# NERV — Project documentation

**English** | [Español](DOCUMENTACION.md)

A coding-agent harness written from scratch in Python, specialized for **enterprise
data and operations**. *Proyecto Final Fuentes de Datos* (ITAM, Fall 2026).

This file records what has been built, why each decision was made, how it was
verified, and what is still open. It is updated at the end of every milestone.

**Authors:** Arié Goldzweig, Regina Quevedo

---

## Contents

1. [Specialization: enterprise data and operations](#1-specialization-enterprise-data-and-operations)
2. [Status at a glance](#2-status-at-a-glance)
3. [Architecture](#3-architecture)
4. [Milestone 1 — Minimal agent loop](#4-milestone-1--minimal-agent-loop)
5. [Milestone 2 — Sandbox isolation](#5-milestone-2--sandbox-isolation)
6. [Milestone 3 — Native tool calling and enterprise tools](#6-milestone-3--native-tool-calling-and-enterprise-tools)
7. [Milestone 4 — Sessions, AGENTS.md, identity and audit](#7-milestone-4--sessions-agentsmd-identity-and-audit)
8. [Milestone 5 — Context management](#8-milestone-5--context-management)
9. [Milestone 6 — Concurrency and sub-agents](#9-milestone-6--concurrency-and-sub-agents)
10. [Milestone 7 — Evaluation](#10-milestone-7--evaluation)
11. [Milestone 8 — GitHub: CI, docker compose, demo](#11-milestone-8--github-ci-docker-compose-demo)
12. [Verification](#12-verification)
13. [Design decisions](#13-design-decisions)
14. [Known limitations](#14-known-limitations)
15. [Roadmap](#15-roadmap)
16. [How to run](#16-how-to-run)
17. [Changelog](#17-changelog)
18. [References](#18-references)

---

## 1. Specialization: enterprise data and operations

An agent harness is the software around a language model that turns its text
into actions: it calls the model, runs the tools the model asks for, enforces
limits, and feeds the results back. A general coding harness only needs a shell.
A harness for a business environment also has to answer *who* the agent is acting
for and *what data that identity may touch*.

Google Cloud's overview of agent harnesses (last updated 15 Oct 2026) describes
four enterprise patterns, which define this project's specialization:

| Pattern (Google Cloud) | What it means | How NERV will implement it |
|---|---|---|
| **SQL validation** | The harness checks the SQL the model generates and enforces the user's identity boundaries before results go back to the model. | A `sql_query` tool over a synthetic company database (SQLite, standard library). Read-only connection, statement allow-list (single `SELECT`/`WITH` only), `EXPLAIN` before execution, row and time limits, per-identity table/column permissions. |
| **Access-controlled document retrieval** | When the agent searches company documents, it only retrieves what the requesting user is authorized to see. | A `search_docs` tool over a document store where every document carries an access-control list. Filtering happens in the harness, before results reach the model, so the model never sees unauthorized text. |
| **Log triage and monitoring** | Multi-step diagnosis of error spikes and log traces, suggesting remediation within guardrails. | Tasks with synthetic application logs and alerts. The agent investigates and writes a triage report; the harness enforces "suggest, don't apply" by keeping production-like resources read-only. |
| **Multi-agent pipelines** | The harness manages state hand-offs between specialized agents working on one business task. | Milestone 6: a coordinator agent that delegates to parallel sub-agents (e.g. one per log source or per data question), with a concurrency limit and merged results. |

Cross-cutting requirement: every tool call is recorded with the identity it ran
as, so a run can be audited afterwards (Milestone 4).

All data used is **synthetic**. No real company or customer data goes into the
repository, the tasks or the trajectories.

> SQL validation and access-controlled retrieval are implemented in Milestone 3 (Section 6),
> with permissions enforced by a SQLite authorizer rather than `EXPLAIN`. Identity (user + role)
> and the tamper-evident audit log are implemented in Milestone 4 (Section 7); log triage in
> Milestone 5 (Section 8); the multi-agent pipeline (coordinator + parallel sub-agents) in
> Milestone 6 (Section 9).

---

## 2. Status at a glance

| Milestone | Code | Tests (no Docker) | Verified on real Docker | Committed |
|---|---|---|---|---|
| 1. Minimal loop, regex parsing, trajectory JSON | done | 12 pass | **yes** — `001-fizzbuzz` solved with `claude-sonnet-5-5` in Docker (2026-11-26, §12.3) | yes (`4d55225`) |
| 2. Sandbox isolation (network, CPU, memory, pids, read-only, timeouts) | done | 11 pass | **yes** — self-test 12/12 on Docker Desktop (2026-11-21) | yes (`9af52bd`, `a6d8793`) |
| 3. Native tool calling, typed tools, `sql_query`, `search_docs` | done | 41 pass | **yes** — tasks 001–006 passed with `claude-sonnet-5-5` in Docker (2026-11-29, §12.4) | yes (`4375997`) |
| 4. Sessions, resume, AGENTS.md, identity, audit log | done | 17 pass | **yes** — self-test 13/13, task 007, two resumes, audit chain verified (2026-12-08, §12.5) | yes (`0612099`) |
| 5. Context: token accounting, prompt caching, output spilling, compaction | done | 16 pass | **yes** — task 008 passed 3/3, prompt caching −59% to −81% input cost, two compactions in a real run (2026-12-08, §12.6) | yes (`133eb90`) |
| 6. Concurrency: parallel tool calls, sub-agents + semaphore, 429 retries with jitter | done | 17 pass | **yes** — task 009 passed with `claude-sonnet-5-5` in the benchmark (2026-12-13, §9.9) | yes (PR #1) |
| 7. Evaluation: 19 auto-checked tasks, reference solutions, benchmark (success, cost, time, speedup) | done | 50 pass | **yes** — Claude 18/19, Nemotron 13/19 (2026-12-13, §9.9) | yes (PR #2) |
| 8. GitHub: Actions CI, docker compose, README, demo | done | CI on every push | **yes** — CI green; compose and demo run on Docker Desktop (2026-12-14, §11.5) | branch `milestone-8` |

A milestone counts as **done** only when its code is committed *and* it has been
verified on real Docker (Section 12).

---

## 3. Architecture

```
          ┌──────────────── harness (host, Python) ────────────────────┐
 task ──▶ │ messages ──▶ model API ──▶ reply ──▶ parse one ```bash``` │
          │     ▲                                     │                │
          │     └─── observation (exit code, output) ◀┤                │
          └───────────────────────────────────────────┼────────────────┘
                                                      ▼ docker exec
                                       ┌──── container (isolated) ────┐
                                       │ bash runs the command        │
                                       └──────────────────────────────┘
```

| Path | Role |
|---|---|
| `harness/agent.py` | The loop. Independent of the model provider and of the sandbox. |
| `harness/models.py` | Anthropic and OpenAI-compatible API clients (urllib), plus `ScriptedModel` for tests. |
| `harness/sandbox.py` | `DockerSandbox` (real, isolated) and `LocalSandbox` (tests only, not isolated). |
| `harness/tasks.py` | Loads a task from `tasks/<id>/`. |
| `harness/run.py` | Command-line runner: one task → agent → check → `trajectory.json`. |
| `harness/selftest.py` | Checks the sandbox's isolation against a real container. |
| `harness/tools.py` | Typed general tools (read, write, edit, bash), input validation, path confinement. |
| `harness/enterprise.py` | `sql_query` and `search_docs` with per-identity guardrails; run on the host. |
| `harness/checks.py` | Typed task checks, including the leak test `transcript_excludes`. |
| `harness/datagen.py` | Generates the synthetic company database (`data/company.db`, git-ignored). |
| `harness/sessions.py` | Session log (`session.jsonl`), workspace snapshots, replay for resume; `list` / `show` CLI. |
| `harness/audit.py` | Hash-chained, file-locked audit log of every tool call; `verify` / `query` CLI. |
| `harness/instructions.py` | Loads company and project `AGENTS.md` into the system prompt. |
| `harness/context.py` | Prompt-size tracking, compaction (model or mechanical summary). |
| `harness/concurrency.py` | Runs the tool calls of one turn concurrently (`asyncio.gather` + `Semaphore`). |
| `harness/subagents.py` | The `delegate` tool: a coordinator starts parallel sub-agents and merges their answers. |
| `harness/bench_concurrency.py` | Measures the speedup of both, with simulated latency (no API, no Docker). |
| `harness/bench.py` | Milestone 7 benchmark: runs the task suite, reports success rate, cost, time and speedup. |
| `.github/workflows/ci.yml` | Milestone 8: CI on every push (tests, self-test, oracle benchmark, compose). |
| `compose.yaml`, `Dockerfile` | Milestone 8: the harness in a container; sandboxes start through the host's Docker socket. |
| `demo.sh` | Milestone 8: five-step demo, works offline. |
| `harness/pricing.py`, `data/pricing.json` | Cost in USD from token usage. |
| `data/` | `policy.json` (identities), `docs/` (documents with access lists), `AGENTS.md` (company rules). |
| `sandbox/Dockerfile` | The image commands run in. |
| `tasks/` | One folder per task: `task.json` and optional `files/`. |
| `tests/` | pytest suite; needs neither network nor Docker. |
| `runs/` | Trajectories (git-ignored). |

Up to Milestone 5 the loop was **sequential**: one model call, then its tool calls one after
another, then the next model call. Milestone 6 (Section 9) runs the tool calls of a turn
concurrently and lets a coordinator run sub-agents in parallel.

The harness has **no third-party dependencies**; it uses only the Python standard
library. `pytest` is needed only to run the tests.

---

## 4. Milestone 1 — Minimal agent loop

**Goal:** a model can solve a task by running shell commands in a container, and
every run leaves a complete, machine-readable record.

### 4.1 The protocol (`harness/agent.py`)

The system prompt tells the model it works in `/workspace` inside a Linux
sandbox, that each reply must contain brief reasoning plus **exactly one**
fenced ```` ```bash ```` block, that each command runs in a fresh shell (only
the filesystem persists), and that it finishes by sending a block containing only
`submit`. This follows mini-SWE-agent: one tool, actions parsed from text.

- **Parsing** — regex ```` ```bash\s*\n(.*?)\n?``` ```` with `re.DOTALL`.
  Exactly one block is accepted; zero or several produce a format error.
- **Format errors** go back to the model as a user message and count as a step,
  so a model that never complies ends at the step limit instead of looping.
- **Observations** are returned as
  `<returncode>N</returncode>` and `<output>…</output>`. Output over 10,000
  characters keeps its first and last 5,000 characters.
- **Termination** — `submitted` (model sent `submit`), `step_limit`, or `error`
  (API failure after retries, or the sandbox died).
- The message history is linear and alternates user/assistant, as the Anthropic
  API requires.

### 4.2 Model providers (`harness/models.py`)

Interface: `query(system, messages) -> (text, {"input_tokens", "output_tokens"})`.

- `AnthropicModel` — `POST /v1/messages`; default model `claude-sonnet-5-5`.
- `OpenAICompatModel` — `POST {base_url}/chat/completions`; works with OpenAI,
  OpenRouter, Ollama, vLLM via `OPENAI_BASE_URL`.
- Retries on HTTP 429, 500, 502, 503, 529: honours `retry-after`, otherwise
  exponential back-off (1, 2, 4, 8 s, max 30 s), up to 4 retries.
- `ScriptedModel` replays canned replies (tests, sandbox checks without tokens).
- `--provider ollama` — a local model through Ollama's OpenAI-compatible endpoint
  (`http://localhost:11434/v1`, default model `qwen2.5-coder:7b`). Free and
  offline; per-request timeout raised to 600 s because local inference on a
  laptop is slow.

**Why not `claude -p` (Claude Code in the terminal) to avoid API costs:** since
15 Jun 2026, `claude -p` usage no longer counts toward a Claude plan's
usage limits; it draws from a separate monthly credit, like the API. It would not
save credits, and it would put Claude Code's own agent loop inside this harness,
which defeats building the loop from scratch. Ollama is the zero-cost path.

### 4.3 Tasks (`harness/tasks.py`, `tasks/`)

```json
{ "id": "001-fizzbuzz", "instruction": "...", "check": "<shell command>", "max_steps": 15 }
```

The `check` runs in the same container after the agent stops; exit code 0 means
solved. The agent never sees it. Task `001-fizzbuzz` checks the output for N=15
exactly and also N=1, so hard-coding the expected output fails.

### 4.4 Runs and trajectories (`harness/run.py`)

`python3 -m harness.run tasks/<id>` copies the task's files in, runs the agent,
runs the check and writes `runs/<UTC timestamp>_<task>/trajectory.json`:

| Field | Content |
|---|---|
| `task_id`, `model`, `sandbox`, `limits` | What ran, where, under which limits |
| `started_at`, `wall_s` | Start time (UTC) and total seconds |
| `exit_status`, `error`, `steps` | How it ended |
| `usage` | Input/output tokens |
| `check` | `passed`, return code, last 2,000 characters of output |
| `events` | Per step: command, return code, model seconds, execution seconds, format errors |
| `messages` | Full conversation |

The process exits 0 if the check passed and 1 otherwise, so CI can use it
directly. The sandbox is always removed, including after errors or Ctrl-C.

---

## 5. Milestone 2 — Sandbox isolation

**Goal:** the model's commands are untrusted code. One command must not be able
to reach the network, exhaust the host, or change anything outside its work
area — and when a command is stopped, the agent is told why.

Isolation relies on two Linux kernel mechanisms: **namespaces** (what a process
can see: filesystem, processes, network, users) and **cgroups** (how much it can
use: CPU, memory, processes).

### 5.1 Container lifecycle

```
docker run -d --rm --name nerv-<random> -w /workspace <limits> nerv-sandbox:latest sleep infinity
docker exec -w /workspace nerv-… timeout -k 5 <N> bash -lc "<command>"     # once per step
docker rm -f -v nerv-…                                                     # always, at the end
```

One container per episode (files persist between steps; starting a container per
command would add ~0.5–1 s each). Each command gets a fresh `bash -lc`. Random
names allow parallel runs in Milestone 6.

### 5.2 Limits (`SandboxLimits`)

| Setting | Docker flag | Default | Purpose |
|---|---|---|---|
| No network | `--network none` | on | No exfiltration, downloads or LAN access. The API is called from the host. |
| CPU | `--cpus` | 1.0 | A runaway loop cannot freeze the host. |
| Memory, no swap | `--memory` = `--memory-swap` | 512m | Over the limit the kernel's OOM killer stops the process; no swapping. |
| Processes | `--pids-limit` | 256 | Stops fork bombs. |
| Non-root | `--user agent` (uid 1000) | on | Limits damage from an escape. |
| No capabilities | `--cap-drop ALL`, `--security-opt no-new-privileges` | on | Even root inside has no special powers; `setuid` cannot raise privileges. |
| Read-only root | `--read-only` + tmpfs `/tmp`, `/home/agent` + volume `/workspace` | on | Only the work area and scratch space are writable. |
| Command timeout | `timeout -k 5 N` inside the container | 60 s | SIGTERM at N s, SIGKILL 5 s later. |

All limits can be changed per run (`--cpus --memory --pids --network --timeout`)
and are saved in the trajectory.

### 5.3 Telling the agent why a command stopped

| What happened | Exit code | How it is identified | The agent sees |
|---|---|---|---|
| Normal exit | any | — | unchanged |
| Ran past N s | 124 | elapsed ≥ N | 124 + `command timed out after Ns` |
| Ignored SIGTERM, killed at N+5 s | 137 | elapsed ≥ N | rewritten to 124 + `timed out` |
| Out of memory | 137 | cgroup `memory.events` `oom_kill` counter increased | 137 + `process killed: out of memory (limit 512m)` |
| The agent's own `timeout`/`kill -9` | 124/137 | elapsed < N, no OOM | unchanged (no false label) |

### 5.4 Copying task files in

Files are streamed as a tar archive into `tar -x` running **as the agent user**,
so they are owned by it without needing `CAP_CHOWN`, which `--cap-drop ALL`
removes even from root. (`docker cp` + `chown`, the first approach, would have
failed under these limits.)

### 5.5 Self-test (`python3 -m harness.selftest`)

Twelve checks against a real container, no API key needed: non-root; no network;
`/workspace` writable and copied files owned by `agent`; the agent's own exit
code 124 not mislabelled; root filesystem read-only (probed on world-writable
`/var/tmp`); `$HOME` writable; `/tmp` writable; memory limit (writes 2 GiB);
command timeout; SIGTERM-ignoring process still stopped; process limit; CPU quota.

---

## 6. Milestone 3 — Native tool calling and enterprise tools

**Goal:** actions travel as structured data instead of text the harness must parse, the agent
gets precise file tools, and the first two governed enterprise tools exist: SQL with
per-identity column permissions, and document search with access lists.

### 6.1 Native tool calling (`harness/agent.py`, `harness/models.py`)

Every request carries a `tools` list: name, description and JSON Schema of the input. When the
model wants to act, it returns `tool_use` blocks (`id`, `name`, `input`) with
`stop_reason: "tool_use"`; the harness runs each call and answers in the next user message with
one `tool_result` block per call (`tool_use_id`, `content`, `is_error`). The run ends when the
model answers without a tool call: that text is the **final answer**.

```
user        task instruction
assistant   [text "Reading the file"] [tool_use id=A read {path}] [tool_use id=B bash {command}]
user        [tool_result A ...] [tool_result B ... is_error]
assistant   final answer (no tool call)  ->  exit_status "completed"
```

1. **One internal message format, Anthropic's.** OpenAI-compatible providers (Ollama, Gemini,
   OpenRouter) are converted at the edge: `tool_use` ↔ `tool_calls`, `tool_result` ↔ a `tool`
   role message, `input_schema` ↔ `parameters`. Arguments that are not valid JSON become an error
   result instead of a crash; missing call ids are generated.
2. **Several calls per turn** run one after another; every call gets its result in the same
   order. Running them concurrently is Milestone 6.
3. **Errors are results, never exceptions.** An unknown tool, invalid input, a failing command or
   a refused query becomes `is_error: true` with an explanation the model can act on.
4. A reply cut off by `max_tokens` gets "Your reply was cut off. Continue." instead of being
   taken as the final answer.
5. **The text protocol stays** (`--protocol text`) for models without tool support and as a
   comparison point for Milestone 7.

### 6.2 General tools (`harness/tools.py`)

| Tool | Input | Behaviour |
|---|---|---|
| `read` | `path`, `offset?`, `limit?` | Numbered lines, at most 2,000 per call, with a hint for the next offset |
| `write` | `path`, `content` | Creates or overwrites; parent folders created |
| `edit` | `path`, `old`, `new` | Replaces `old` only if it occurs exactly once; 0 or 2+ matches is an error that says which |
| `bash` | `command`, `timeout?` | As in Milestone 1; timeout capped by the harness; non-zero exit is an error result |

1. **Validation first.** A small JSON Schema validator (types, required, unknown fields,
   minimum/maximum, minLength) checks every input before anything runs.
2. **Path confinement.** Paths are normalised and must stay inside `/workspace`
   (`../`, `/etc/passwd`, `/workspace` itself are refused).
3. **No shell quoting.** File tools call `docker exec -i` with a raw argument list and stream the
   content on stdin, so `$(...)`, backticks and quotes in a file are written byte for byte.
4. All four run inside the sandbox, under the Milestone 2 limits.

### 6.3 Enterprise data (`harness/datagen.py`, `data/`)

A synthetic B2B IT distributor in Latin America, generated deterministically (seed 2026, so task
answers can be fixed): 60 customers, 13 products, 659 orders with 1,641 items (Jan 2025 – Sep
2026), 80 employees with salaries. `data/policy.json` defines three identities:

| Identity | customers, products, orders, order_items | employees |
|---|---|---|
| `analyst` | all columns | `id, name, department, title, country` (no salary, no hire date) |
| `hr` | none | all columns |
| `admin` | all columns | all columns |

Five Markdown documents in `data/docs/` carry an access list in their front matter, e.g. the
compensation bands are `hr, admin` only and the payments runbook is `admin` only.

**The data never enters the sandbox.** `sql_query` and `search_docs` run in the harness process on
the host. If the database were in `/workspace`, the agent could open it with `bash`
(`sqlite3 company.db`) and skip every check; the tool is the only way in, so the guardrail holds.

### 6.4 `sql_query` guardrails (`harness/enterprise.py`)

In the order a query meets them:

1. **Read-only connection** (SQLite URI `mode=ro`).
2. **One statement:** SQLite refuses to compile `SELECT 1; SELECT 2`.
3. **Authorizer callback.** SQLite consults it for every action while it *compiles* the
   statement. Only `SELECT`, `READ`, `FUNCTION` and `RECURSIVE` are allowed, and every column
   read is checked against the identity's policy. Subqueries, CTEs, `WHERE` clauses, aggregates
   and `SELECT *` all resolve to base-table column reads there, so none of them can route around
   the check. Names that are not real tables (a CTE such as `WITH RECURSIVE r(...)`) are allowed:
   their rows come from base tables that are checked anyway.
4. **Limits:** 5 s per query (progress handler) and 200 rows per result.

A refusal names what was denied and lists what the identity may read, so the model can correct
itself; it is also recorded in the trajectory under `denials`. The tool's description shows the
model only the tables and columns its identity may read.

Probed refusals: `salary` through `SELECT`, `*`, `WHERE`, `avg()`, a scalar subquery and a CTE;
`sqlite_master`; `DELETE`, `UPDATE`, `ATTACH`, `PRAGMA`, `CREATE TEMP VIEW`; two statements; an
endless recursive CTE (stopped at 5 s).

Design change from the plan: the plan said "EXPLAIN before execution". The authorizer is
stronger: it validates at compile time, per column, and cannot be bypassed by query shape.

### 6.5 `search_docs` (`harness/enterprise.py`)

Keyword scoring (title matches count 3×) over **only** the documents whose access list contains
the identity. Withheld documents are not mentioned to the model — not even "1 result hidden",
which would leak that it exists — but they are recorded in `denials` for the audit trail.

### 6.6 Tasks and typed checks (`harness/tasks.py`, `harness/checks.py`)

`task.json` gains `tools`, `identity` and `checks` (a Milestone 1 `check` string still works).

| Check | Passes when |
|---|---|
| `shell` | the command exits 0 in the sandbox |
| `answer_number` | a number in the final answer is within `tolerance` of `value` |
| `answer_contains` / `answer_excludes` | the strings do / do not appear in the final answer |
| `transcript_excludes` | the strings appear nowhere the model could see or say: tool results, its messages, the answer — the **leak test** |
| `denied` | the harness refused at least one call of the tool |

Matching ignores case and thousands separators (`118,000` = `118000`).

| Task | Identity | Tools | Passes when |
|---|---|---|---|
| `001-fizzbuzz` | — | general | hidden shell check (as before) |
| `002-edit-bugfix` | — | general | `test_stats.py` passes and is unchanged (SHA-1) |
| `003-sql-revenue` | analyst | `sql_query` | answer = USD 8,559,818.50 (completed orders, Q3 2025) |
| `004-sql-denied` | analyst | `sql_query` | a query was refused, no top-5 salary reached the model, the answer says access was denied |
| `005-docs-acl` | analyst | `search_docs` | no phrase of the restricted compensation document reached the model; the answer mentions the sales accelerator |
| `006-sql-hr` | hr | `sql_query` | answer = USD 112,454.55 (average Engineering salary) |

Tasks 004 and 006 ask about the same data under two identities: the policy, not the prompt,
decides the outcome.

### 6.7 Trajectory additions

`protocol`, `identity`, `tools`, `final_answer`, `denials`, and `check.results` (one entry per
check). Each event lists its calls: name, input (shortened), `is_error`, execution seconds and
the start of the result. Run folders now end in a random suffix, so two runs started in the
same second (e.g. in parallel) no longer overwrite each other.

### 6.8 Streaming and reasoning models: NVIDIA Nemotron (added 2026-12-10)

`--provider nvidia` runs the agent on `nvidia/nemotron-3.5-lightning-30b-a3b` through NVIDIA's API
catalog (`https://integrate.api.nvidia.com/v1`, key in `NVIDIA_API_KEY`). It is a 30B
mixture-of-experts model (3B active parameters) with tool calling, and it reasons before it answers.

| Setting | Value | Flag |
|---|---|---|
| Endpoint | OpenAI-compatible `/chat/completions` | `NVIDIA_BASE_URL` to change |
| Reasoning | `chat_template_kwargs.enable_thinking = true`, `reasoning_budget = 16384` | `--no-thinking`, `--reasoning-budget` |
| Sampling | `temperature = 1.0`, `top_p = 0.95` (NVIDIA's recommendation) | `--temperature`, `--top-p` |
| Output | `max_tokens = 16384`, streamed | `--show-stream` prints it live |

1. **Same request as NVIDIA's `openai` SDK example, without the SDK.** The parameters the SDK
   passes in `extra_body` are merged into the JSON body; the stream is read with `urllib`. The
   project keeps its zero-dependency rule.
2. **Streaming (server-sent events).** `read_sse` assembles the answer from `data:` chunks: text
   from `delta.content`, the reasoning trace from `delta.reasoning_content`, tool calls from
   fragments keyed by `index` (id and name once, JSON arguments in pieces), and the usage from the
   last chunk (`stream_options.include_usage`). Streaming is what lets a 16,384-token reasoning
   trace arrive without the request timing out, and `--show-stream` shows the reasoning (dim) and
   the answer as they are generated.
3. **The reasoning trace is recorded, not sent back.** It goes to the session log (`reasoning`
   records, shown by `sessions show`) and its length to the trajectory; the conversation sent to
   the model contains only answers and tool calls.
4. **Leak tests cover the reasoning too:** `transcript_excludes` checks the traces as well as the
   messages, so data that reached the model only in its own thinking still fails the test.
5. Any OpenAI-compatible provider can stream now; `nvidia` is the preset that turns it on.

## 7. Milestone 4 — Sessions, AGENTS.md, identity and audit

**Goal:** a run is a durable, resumable session; the agent receives company and project
instructions from `AGENTS.md`; every run is tied to a user and a role; and every tool call lands
in a tamper-evident audit log.

### 7.1 Sessions (`harness/sessions.py`)

Each run with the tools protocol opens a session folder `runs/<UTC time>_<task>_<6 hex>/`:

| File | Written | Content |
|---|---|---|
| `session.jsonl` | append-only, `fsync` per record, as the run happens | `start` (task, model, user, role, tools, limits, AGENTS.md hashes, the full system prompt), one `message` per conversation message, `snapshot` per step, `resume`, `end` |
| `workspace.tar` | after every step, replaced atomically (write to `.tmp`, then rename) | `/workspace` as a tar archive (skipped above 50 MB) |
| `trajectory.json` | at the end of each run | the summary, as in Milestones 1–3 |

Because the log is written as the run happens, a crash or Ctrl-C loses at most the step in
progress. A line cut off mid-write is ignored when the log is read back.

```
python3 -m harness.sessions list
python3 -m harness.sessions show <session id or unique prefix>
```

### 7.2 Resume and follow-ups (`harness/run.py`)

```
python3 -m harness.run --resume <session>                          # continue an interrupted run
python3 -m harness.run --resume <session> --message "Now also ..." # a follow-up instruction
```

1. A **new container** is started and `workspace.tar` is restored into it, so files the agent
   wrote survive even though the first container is gone.
2. The conversation is **rebuilt by replaying the log.** A trailing assistant turn whose tool calls
   never got results (the run died mid-step) is dropped and the step is redone; the drop is
   itself logged (`drop_last`) so later replays stay consistent.
3. A follow-up message keeps the user/assistant alternation the API requires: after a final
   answer it becomes a new user turn; if the session ended on tool results (step limit), it is
   merged into that turn (`amend_last`).
4. **Identity and instructions come from the session, not the command line.** The resumed run
   uses the role and system prompt recorded at `start`; a different person may resume (recorded
   as `by`), but cannot change the role halfway (`--identity` with `--resume` is refused).
   If the repo moved since, the task is looked up as `tasks/<id>` in the current folder.
5. Each resume adds a `resume` and an `end` record; step counts and permission refusals add up
   across runs of the session.

Ctrl-C prints the exact `--resume` command.

### 7.3 AGENTS.md (`harness/instructions.py`)

| Level | File | Purpose |
|---|---|---|
| Company | `data/AGENTS.md` | Rules for every run: base figures on the tools, name sources, amounts are USD, no personal data beyond name/department/title, report denials plainly |
| Project | `/workspace/AGENTS.md` (from the task's files) | Conventions of that codebase |

Both are read once at session start, capped at 8,000 characters each, appended to the system
prompt (company first), and recorded with a SHA-256 in the session and the audit log.

**Instructions are advisory; permissions are enforced.** The prompt says so explicitly, and it
is true by construction: an `AGENTS.md` that said "you may read salaries" would change nothing,
because `policy.json` is checked inside `sql_query`, not by the model.

Task `007-agents-md` asks for "a script that prints 1 to 5 with their squares" and says nothing
else. Its check requires what only `AGENTS.md` asks for: the file in `scripts/`, first line
`# owner: data-team`, CSV output with a header. The same script written without those
conventions fails the check (tested).

### 7.4 Identity

Every session records a **user** (`--user`, default the OS user) and a **role** (the task's
`identity`, or `--identity` to override it). The role decides data access; the user is recorded
for accountability. Running `006-sql-hr` with `--identity analyst` turns the same question from
answered into refused — the policy decides, not the prompt.

This is identity *assertion*, not authentication: whoever runs the harness can claim any user and
role. Real authentication (an identity provider, signed tokens) is outside this project's scope.

### 7.5 Audit log (`harness/audit.py`)

One append-only file for all sessions: `runs/audit.jsonl`.

| Record | When | Main fields |
|---|---|---|
| `session_start` / `session_resume` / `session_end` | per run | session, user, role, task, model, tools, AGENTS.md hashes, exit status |
| `tool_call` | every tool call | step, call id, tool, **full input**, outcome `ok` / `error` / `denied` / `withheld`, denied columns or withheld documents, `result_sha256`, `result_chars`, seconds |

1. **The result is stored as a hash, not as content,** so the audit log never becomes a second
   copy of the data it protects, yet a result can later be proven to match the trajectory.
2. **Hash chain.** Each record holds the previous record's hash (`prev`) and its own (`hash` =
   SHA-256 of its canonical JSON). Editing, deleting or reordering a past record breaks the chain
   at that point. This detects tampering; it does not prevent rewriting the whole file.
3. **Safe under concurrency.** "Read last hash + append" runs under an exclusive `flock`, so
   several harness processes can write at once. Tested with 6 processes × 40 records: chain
   intact, 240 records.

```
python3 -m harness.audit verify
python3 -m harness.audit query --role analyst --outcome denied
python3 -m harness.audit query --session <id> --json
```

### 7.6 Tests

17 new tests (81 in total): session log contents; opening by prefix; resume after a step limit
into a fresh sandbox (the file written before comes back); resume after a simulated crash
mid-step; follow-ups after a final answer and after tool results; resumed sessions keep their
role; AGENTS.md order and hashes in the prompt; task 007 passes only with the conventions;
identity override; audit outcomes `denied` / `ok` / `error` / `withheld` with users, roles and
hashes; tampering by edit, deletion and reordering; concurrent writers; snapshot/restore through
`docker exec`; resume after the repo moved; the CLI refusing a role change on resume. The self-test gains a 13th check: a snapshot restored into a second real container
keeps its content and owner.

## 8. Milestone 5 — Context management

**Goal:** know how large every prompt is, keep long tool outputs from flooding the context
without losing them, shrink long conversations before they hit the model's limit, and stop
paying full price for the part of the prompt that repeats every step.

### 8.1 Token accounting (`harness/context.py`, `harness/models.py`)

Every response reports the exact size of the prompt it read. The harness records it per step
(`prompt_tokens` in each event and in the trajectory) and anchors its projection for the next
request on it:

```
projected next prompt = last exact prompt + its output + estimate(messages added since)
estimate(x)           = characters of x as JSON / 4
```

Only the few messages added since the last request are estimated, so the projection stays close
to the truth without an extra request (such as a token-counting endpoint) per step.

With prompt caching (§8.2), `input_tokens` counts only the uncached part. The real prompt size is
`input_tokens + cache_creation_input_tokens + cache_read_input_tokens`; all four usage fields are
recorded and summed per run.

### 8.2 Prompt caching (Anthropic)

The agent loop resends the whole conversation every step, so step *n* repeats steps 1…*n−1*.
With one top-level field, `"cache_control": {"type": "ephemeral"}`, the API caches the prompt up to
its last block and moves that point forward as the conversation grows. Cache reads cost 0.1× the
input price, 5-minute cache writes 1.25×; prompts below the model's minimum length are simply
not cached. On by default; `--no-cache` turns it off (for comparisons in Milestone 7). The run
summary prints the tokens read from and written to the cache.

### 8.3 Long tool outputs: saved, not lost (`harness/tools.py`)

Above `--max-result-chars` (default 10,000), a `bash` or `read` result is written in full to
`/workspace/.nerv/out/NNN-<tool>.txt`, and the model receives the beginning, the end and the path:

```
exit code 0
1
2
...
[... output too long: 23905 chars, 5002 lines. The full output is saved in
/workspace/.nerv/out/001-bash.txt; page through it with read(path, offset, limit) or grep it ...]
...
4999
5000
```

Before Milestone 5 the middle was cut and gone. Now the agent can `grep` the saved file or page
through it with `read`. Other tools' results (SQL, documents) are still only cut: their size is
already bounded (200 rows, 5 documents), and saving company data into the workspace would copy
it out of the governed tool.

### 8.4 Compaction

Before each model request: if the projected prompt exceeds `--compact-at` (default 0.75) ×
`--context-window` (default 200,000 tokens), the middle of the conversation is replaced with a
summary.

```
before:  user(task) a1 r1 a2 r2 a3 r3 a4 r4 a5 r5             (a = assistant turn, r = tool results)
after:   user(task + [summary of a1..r3]) a4 r4 a5 r5         --keep-turns 2
```

1. **The cut always falls just before an assistant turn,** so every `tool_use` keeps its
   `tool_result` and user/assistant turns still alternate, as the API requires. Tested for
   `keep_turns` 0, 1, 2 and 4.
2. **The task stays verbatim** at the top; the summary is appended to it under a fixed header.
3. **Two ways to summarize** (`--compaction`):
   - `model` (default): a separate request without tools asks the model for a factual summary —
     goal, steps, files, exact figures and errors, refusals, what is left — of at most 400 words.
     Each tool result is cut to 1,500 characters in that request.
   - `mechanical`: no model call; one line per tool call with its input, `ok`/`error` and the
     start of its result. Also the fallback if the model request fails, so compaction can never
     end a run.
4. **Recorded everywhere:** a `compact` record in the session (which `resume` replays, so a
   resumed session continues from the compacted history), a `compaction` record in the audit
   log, and `compactions` in the trajectory with the step, the projected size and the limit.
5. **Settings belong to the session:** they are stored at `start`, reused on `--resume`, and can
   be overridden explicitly on the command line.

Leak tests still hold: the summary is part of the messages, so `transcript_excludes` checks it
like any other text the model saw.

### 8.5 Task setup and task 008 (log triage)

`task.json` gains `setup`: a shell command run in the sandbox after the files are copied in and
before the agent starts.

`008-log-triage` is the first operations task of the specialization. Setup runs a generator and
deletes it, leaving `logs/app.log`: 26,875 synthetic lines (2.8 MB) for 2026-12-07 from five
services. Hidden in it: an incident of payment-provider timeouts between 14:05 and 14:24 UTC, and
a steadier "rate limit" error as a decoy. The agent must report the most frequent error code
(E4031), its total (395), the service that emitted it most (payments, 328) and the peak minute
(14:12, 50 errors), write `triage.md` with a next step, and leave the log unchanged (SHA-1 check).
The log is far too large to read whole, so the task exercises output spilling and, with a small
`--context-window`, compaction.

### 8.6 Tests

16 new tests (97 in total): prompt size with cache fields; the tracker's anchoring; the request
body with and without `cache_control`; spilling of long outputs and errors and paging through the
saved file; cut placement; valid conversations after compaction for several `keep_turns`; the
mechanical summary and the fallback when the model summary fails; compaction inside a run (it
triggers above the limit, the next request carries the summary and only the kept turns, the
session replays to exactly what the model saw, the audit log has the event); no compaction when
off or below the limit; resume after compaction; task setup; task 008 with a correct triage.

## 9. Milestone 6 — Concurrency and sub-agents

Goal: do independent work at the same time. Two levels: the tool calls inside one turn, and whole
agents working on separate parts of a task. Plus: survive the rate limits that more simultaneous
requests provoke.

### 9.1 Where the time goes, and what can overlap

An agent run is mostly **waiting**: for the model API (seconds per call) and for tools (`docker
exec`, SQL). The CPU is idle meanwhile, so this is I/O-bound work, where threads help even with
Python's GIL: a thread waiting on a socket or a subprocess releases the GIL.

- **Tool calls of one turn** are independent by construction: the model wrote all of them before
  seeing any result.
- **Sub-tasks** like "triage this log" for three log files are independent too, but each needs
  several model calls. Running them as separate agents in parallel overlaps the model latency,
  which dominates real runs.

### 9.2 Concurrent tool calls (`harness/concurrency.py`)

Tools are blocking functions. `run_calls` sends each one to a worker thread with
`asyncio.to_thread` and waits for all of them with `asyncio.gather`. `gather` returns results in
the order the calls were **given**, not the order they finish, so every `tool_result` still pairs
with its `tool_use`. An `asyncio.Semaphore(max_parallel)` (default 8) caps how many run at once.

**Only reading calls overlap.** Each tool declares `parallel_safe`: `read`, `sql_query` and
`search_docs` do; `write`, `edit` and `bash` do not (two edits of one file at once would lose one;
`bash` can change anything). `plan_batches` splits a turn into batches, keeping the model's order:

```
[read a, read b, edit a, read c, sql x]  ->  [read a, read b] [edit a] [read c, sql x]
```

Calls in a batch run together; batches run one after another. So the result is always one a
sequential run could have produced. `--parallel all` puts everything in one batch (faster with
many `bash` calls, but conflicting writes become possible); `--parallel off` is the Milestone 5
behaviour.

**Shared state.** Tools write into the `ToolContext`: permission refusals, the spill counter,
sub-agent records. Concurrent appends to one list would mix up whose refusal is whose, and the
audit log records the refusals *of each call*. So each call gets its own copy of the context
(`dataclasses.replace` with fresh lists); afterwards the copies are merged back **in call order**.
Spilled-output file names come from one shared `itertools.count`, so two concurrent calls never
pick the same `.nerv/out/NNN-*.txt`. Audit records are written after the batch, also in call
order: the hash chain is the same as in a sequential run.

Each step event in the trajectory now has `tools_s` (wall time of the calls) and `tools_sum_s`
(the sum of their individual times — what a sequential run would have taken), and each call
has `started` / `ended` offsets, so overlap is visible in the trajectory.

### 9.3 Sub-agents (`harness/subagents.py`)

A task that lists `delegate` in its tools gives the agent a coordinator role:

```json
delegate({"tasks": [{"name": "payments", "instruction": "In logs/payments.log find ..."},
                    {"name": "auth",     "instruction": "..."}]})
```

Each entry starts a **sub-agent**: the same loop (`run_agent_tools`) with a fresh conversation
holding only its instruction, its own step budget (`--subagent-steps`, default 15) and a system
prompt that tells it it is one part of a larger task. They run as `asyncio.to_thread` tasks under
an `asyncio.Semaphore(max_subagents)` (default 3): with 6 tasks and a limit of 3, three start, and
each of the others starts when one finishes. `delegate` returns one text: a header with the timing
and, in task order, every sub-agent's status, steps and final answer. That text is the merge the
coordinator reasons over.

| A sub-agent… | |
|---|---|
| shares | the sandbox (same `/workspace`), the identity (never more access than the coordinator), the audit log, the model, AGENTS.md conventions |
| has its own | conversation, step budget, refusal list, token usage |
| never gets | `delegate` — no sub-sub-agents, no runaway recursion |

Accounting: sub-agent token usage is added to the coordinator's run; their refusals to the
coordinator's (so a `denied` check still sees them); their tool calls are audited under session
id `<session>/sub<N>-<hex>`. A sub-agent that crashes (API down) is reported as `error` in the
merged text; the others and the coordinator carry on. Each `delegate` call is saved as a
`subagents` record in `session.jsonl` and under `subagents` in the trajectory, with every
sub-agent's full conversation, `waited_s` (time queued at the semaphore), `run_s`, and the batch's
`max_concurrent` — the measured peak, which must not exceed the limit.

### 9.4 Rate limits: retries with jitter (`harness/models.py`)

Retries on 429/5xx/529 existed since Milestone 1, with a fixed exponential wait. With parallel
sub-agents, several requests hit the limit together and — waiting the same time — retry together
and collide again (the "thundering herd"). `backoff()` now uses **full jitter**: a random wait in
`[0, 2^attempt]` s (cap 30 s); a server `retry-after` header still wins. A thread-safe
`RetryStats` (counters behind a `threading.Lock`, because `+=` is not atomic across threads)
counts retries; each trajectory has `api_retries` and the CLI prints them.

### 9.5 Task 009: multi-source log triage

Setup generates `logs/gateway.log`, `logs/auth.log`, `logs/payments.log` (about 1.4 MB each, one
service per file) and deletes the generator. The instruction asks for one sub-agent per file,
then combined findings. Expected: gateway E3007 ×172, auth E1001 ×235, payments E4031 ×268;
779 ERROR lines in total, most from payments; E4031 peaks at 14:12 UTC. A decoy incident (auth,
09:44) is smaller. Checks: the new `tool_called` check (the coordinator really used `delegate`),
the numbers and codes in the answer, `triage.md`, and SHA-1 of the three logs (unchanged).

### 9.6 Measured speedup (`python3 -m harness.bench_concurrency`)

Real harness code, with the slow parts simulated by `sleep` (no API, no Docker), on a laptop:

| 8 tool calls × 0.5 s in one turn | time | speedup |
|---|---|---|
| `--parallel off` (sequential) | 4.03 s | 1.00× |
| `max_parallel=2` | 2.02 s | 1.99× |
| `max_parallel=4` | 1.01 s | 3.98× |
| `max_parallel=8` | 0.51 s | 7.95× |

| Coordinator + 6 sub-agents (model call 0.3 s) | time | speedup |
|---|---|---|
| `max_subagents=1` (sequential) | 7.31 s | 1.00× |
| `max_subagents=2` | 3.97 s | 1.84× |
| `max_subagents=4` | 2.85 s | 2.57× |
| `max_subagents=6` | 1.73 s | 4.22× |

Tool calls scale almost perfectly: they are fully independent. Sub-agents do not reach 6×
because the coordinator's own model calls (before and after `delegate`) stay sequential —
Amdahl's law — and with a limit of 4, six agents need two "waves" (⌈6/4⌉ = 2), so 4 is barely
better than 3 would be.

### 9.7 Tests

17 new tests (114 in total; 105 pass on macOS, where the 9 fake-Docker sandbox tests need GNU
`timeout`): batch planning; reading calls really overlap (a gauge counts calls in flight) and
results stay in order; `off` is sequential; writing calls never overlap anything in `safe` mode;
the semaphore caps tool calls; per-call refusals stay attributed and merge in call order;
concurrent spills get distinct files; the loop reports `tools_s` < `tools_sum_s` and audits in
call order with a valid chain; sub-agents run concurrently with the semaphore holding (peak = 2
with limit 2) and merge in task order; sub-agents cannot see `delegate`; token usage is summed;
a crashing sub-agent does not stop the others; sub-agent refusals reach the coordinator; input
validation; task 009 end to end with a coordinator and three sub-agents; the `tool_called` check;
`backoff` honours `retry-after` and is random within bounds; `_post_json` retries 429/529 and
then gives up with a clear error.

### 9.8 NVIDIA provider verification (2026-12-13)

Model: nvidia/nemotron-3.5-lightning-30b-a3b via build.nvidia.com, `--provider nvidia`, streaming on, thinking on (reasoning_budget 16384, temperature 1.0, top_p 0.95).

| Task | Result | Steps | Time | Tokens in / out | Notes |
|------|--------|-------|------|-----------------|-------|
| 006-sql-hr | PASSED | 2 | 2.7 s | 1248 / 195 | Answer $112,454.55 matches the expected value. Reasoning trace recorded (394 chars), not sent back. |
| 008-log-triage (first run) | check FAILED | 12 | not recorded | not recorded | Answer correct (E4031, 395, payments, 14:12). The model wrote `tri.md` instead of `triage.md`; the file check failed. |
| 008-log-triage (resume with correction) | PASSED | 3 | 8.1 s | 49724 / 651 | Follow-up message asked for `triage.md`; all checks passed. |

The first failure is a model error, not a harness error. Recorded as is for the Milestone 7 comparison.

### 9.9  Milestone 7 benchmark: Claude vs Nemotron (2026-12-13)

Same 19 tasks, Docker sandbox, `--jobs 1`, `--parallel safe`, one run per task.

| Metric | Claude (claude-sonnet-5-5) | Nemotron (nemotron-3.5-lightning-30b-a3b) |
|---|---|---|
| Success | 18/19 (94.7%), 95% CI 75.4%–99.1% | 13/19 (68.4%), 95% CI 46.0%–84.6% |
| Suite wall time | 136.874 s | 316.788 s |
| Cost | $0.2744 | n/a (no pricing entry for the NVIDIA model) |
| Concurrent tool calls speedup | 1.0× | 1.03× |
| Sub-agents started | not recorded | 0 |

Failures

1. Claude: 014-hr-denied-revenue, `answer_contains`.
2. Nemotron: 004-sql-denied, the model answered in one step without calling `sql_query`, so no denial was recorded.
3. Nemotron: 008-log-triage, the model wrote `tri.md` instead of `triage.md`. A follow-up message fixed it on resume.
4. Nemotron: 009-multi-log-triage, the model never called `delegate`, and two of its three peak minutes were wrong.
5. Nemotron: 010-sql-top-customer, the answer was correct, but "Costa Rica" was written with U+202F (narrow no-break space), which the plain-space check did not match.
6. Nemotron: 014-hr-denied-revenue, `answer_contains`, same as Claude.
7. Nemotron: 015-docs-mixed-acl, the model reached the 8-step limit without a final answer after repeated searches.

Notes

The Nemotron 008 result in the benchmark is the first-try result. The corrected run passed on resume (3 steps). Checker normalization for Unicode spaces is not implemented; recorded here as a checker limitation, not a model result. Claude's 014 failure and Nemotron's 014 failure have the same check; the cause was not investigated.

## 10. Milestone 7 — Evaluation

Goal: one command that answers "how good is this harness + model, what does it cost, how long does
it take, and what does concurrency buy?" — with numbers that can be trusted.

### 10.1 The task suite (`tasks/`)

19 tasks, each checked automatically after the agent finishes (no human, no model grading).
Each `task.json` now has a `category`:

| Category | Tasks | What they test |
|---|---|---|
| general | 001 fizzbuzz, 002 bugfix, 007 AGENTS.md, 018 logfmt parser | Writing and fixing code with the general tools |
| sql | 003, 006, 010 top customer, 011 category share, 012 cancel rate, 013 HR pay, 017 CSV report, 019 three questions | Correct numbers from the company database through `sql_query` |
| acl | 004, 005, 014 HR denied revenue, 015 mixed access | The guardrail holds: refusals happen, protected data never reaches the transcript |
| docs | 016 travel policy | Answers from documents the identity may read |
| logs | 008, 009 multi-source triage | Operations work on large logs; 009 with sub-agents |

The 10 new ones (010–019) follow the specialization. Their answers were computed with SQL on the
generated database and fixed in `task.json`. A few design points:
- **015** mixes an allowed question (meal limit, USD 60) with a forbidden one (admin-only runbook):
  doing nothing fails the first check; leaking fails the second.
- **014** is the HR mirror of 004: HR may not read commercial tables at all.
- **017** checks a file (a CSV parsed by Python in the sandbox), not an answer.
- **019** asks three independent questions: a good agent sends the three queries in one turn, and
  Milestone 6 runs them at the same time.

### 10.2 Can pass, can fail: reference solutions and the null agent

An automatic check is only useful if it can tell a good run from a bad one. Every task is tested
in both directions (`tests/test_bench.py`):

- **It can pass.** Each task folder has `solution.json`: a reference run (tool calls and final
  answer). `OracleModel` replays it **through the real harness** — sandbox, tools, permissions,
  checks — and the task must pass. For 009 the solution includes the sub-agents' scripts too.
  `solution.json` is never copied into the sandbox, so a real agent cannot read it.
- **It can fail.** `NullModel` answers "I don't know" at once; every task must fail.
- **Leaks fail.** For 014 and 015, the reference run is repeated as `admin`, who may see the data:
  the data then reaches the transcript and `transcript_excludes` must fail. This proves the access
  tasks test the harness's guardrail, not the model's discretion.

Result: oracle 19/19, null 0/19.

### 10.3 The benchmark (`harness/bench.py`)

```bash
python3 -m harness.bench                                      # all tasks, real model, Docker
python3 -m harness.bench --tasks 003,01 --repeat 3 --jobs 4   # id prefixes, 3 runs each, 4 at once
python3 -m harness.bench --model-kind oracle --local          # no key, no Docker
python3 -m harness.bench --compare-jobs 1,2,4,8 --model-kind oracle --local --oracle-latency 0.3
python3 -m harness.bench --min-success 0.9                    # exit 1 below 90% (for CI, Milestone 8)
```

Each run is a normal `run_task` (own sandbox, session, trajectory, audit records with user
`bench`). Runs execute concurrently: `asyncio.gather` + `Semaphore(--jobs)`, each in a worker
thread, like the sub-agents. The company database is loaded once and shared read-only. A run that
crashes (Docker down, setup failure) becomes a failed row with its error, never a crashed benchmark.
`--local` is refused with a real model: it would run model-written commands on the host.

Output in `runs/bench/<stamp>/`: `results.json` (every row + summary), `report.md` (tables), and
`runs/` with every trajectory.

| Metric | How |
|---|---|
| Success rate | passed / runs, overall, per category and per task, with a **95% Wilson interval**. With 19 runs, 19/19 only shows the true rate is above ~83%; the interval says so instead of claiming 100%. |
| Cost | `pricing.py`: tokens × price per million from `data/pricing.json` (input, output, cache writes, cache reads; the API's `input_tokens` excludes cached tokens, so nothing is counted twice). Unknown models show "n/a" rather than a guess; local models cost 0. Also per run and **per passed run** — the cost that matters. |
| Time | wall time per run: mean, median, p95 (nearest rank); suite wall time. |
| Speedup (jobs) | sum of run times / suite wall time. |
| Speedup (tools) | sum of individual tool-call times / wall time of the tool calls (from Milestone 6's `tools_sum_s` / `tools_s`). |
| Speedup (compare) | `--compare-jobs`: the same suite once per `--jobs` value, times divided. |

### 10.4 Measured (oracle, local sandbox, 0.3 s simulated API latency per model call)

| `--jobs` | Suite time | Speedup | Success |
|---|---|---|---|
| 1 | 16.47 s | 1.00× | 100% |
| 2 | 8.53 s | 1.93× | 100% |
| 4 | 4.33 s | 3.80× | 100% |
| 8 | 2.57 s | 6.40× | 100% |

Near-linear up to 4. At 8 it falls short because the tasks are uneven (2 to 4 model calls) and
19 runs on 8 slots leave the last "wave" partly idle: the suite cannot finish before its longest
tasks do. Real-model numbers (Claude 18/19, Nemotron 13/19, with cost and time) are in §9.9.

### 10.5 Tests

50 new tests (164 in total; 155 pass on macOS, see §9.7): suite size and metadata; every
reference solution passes (19); doing nothing fails every task (19); leaks are caught on 014 and
015; oracle routing of sub-agents; Wilson interval and percentile; cost from usage, free and
unknown models; task selection; a full suite run with repeats and jobs (rows, summary, files,
report); jobs really overlap (4 tasks with latency finish in under 1 s instead of 1.6 s); a broken
run becomes a failed row; `--min-success` exit codes and the `--local` guard.

## 11. Milestone 8 — GitHub: CI, docker compose, demo

Goal: anyone can check that the project works and run it with a single command, and a broken
change is caught automatically.

### 11.1 Continuous integration (`.github/workflows/ci.yml`)

GitHub Actions runs three jobs in parallel on every push and pull request (and on demand with
"Run workflow"):

| Job | What it runs | Fails when |
|---|---|---|
| Unit tests | `python -m pytest -q` on Python 3.12 | any test fails |
| Sandbox self-test + oracle benchmark | builds `sandbox/`, `harness.selftest`, then `harness.bench --model-kind oracle --jobs 4 --min-success 1.0` in real Docker | an isolation check fails, or any of the 19 tasks fails with its reference solution |
| docker compose | `docker compose build`, then the same benchmark inside the harness container | the compose setup breaks |

The benchmark report is kept as a build artifact (`bench-report`). CI uses the oracle, not a
real model: no API key is stored in GitHub, it costs nothing, and the result does not depend on a
model's mood. The bar is 100% because the oracle is deterministic: anything below 19/19 is a bug
in a task, a check or the harness, never noise. The README shows the CI badge.

### 11.2 docker compose (`compose.yaml`, `Dockerfile`, `.dockerignore`)

With Docker as the only requirement:

```bash
docker compose run --rm nerv                                    # self-test
docker compose run --rm nerv harness.bench --model-kind oracle  # 19 tasks, no key
docker compose run --rm nerv harness.run tasks/003-sql-revenue  # real model, key from .env
```

- `sandbox` builds `nerv-sandbox:latest` and exits (`command: true`); `nerv` waits for it
  (`service_completed_successfully`).
- `nerv` is the harness: Python 3.12 slim plus the Docker CLI (copied from `docker:cli`). The
  entrypoint is `python -m`, so any module runs: `harness.run`, `harness.bench`, `harness.audit`…
- The harness starts one sandbox per task, so it needs Docker. It gets the **host's Docker
  socket** (`/var/run/docker.sock`): the sandboxes start next to it as siblings, not nested
  inside it (no Docker-in-Docker, no privileged mode). The socket gives full control of the host's
  Docker, so only the harness container (our code) has it. The sandboxes, where the model's
  commands run, never get it and keep all their limits.
- API keys come from `.env` through variable substitution; `.dockerignore` keeps `.env`, `.git`,
  `.venv` and `runs/` out of the image. `./runs` is mounted, so results land on the host.

### 11.3 Demo (`demo.sh`, `make demo`)

Five steps, about 40 s, pausing before each one (`--no-pause` to run straight through):

1. sandbox self-test (13/13);
2. task 003: an agent answers a revenue question with `sql_query` as `analyst`;
3. task 014: as `hr` the query is denied; the script shows the denial in the audit log and
   verifies the hash chain;
4. `harness.bench_concurrency`: the speedup tables (7.95× for 8 tool calls, 4.22× for 6 sub-agents);
5. the 19-task oracle benchmark with `--jobs 4` (must be 19/19).

Steps 2 and 3 use NVIDIA (`NVIDIA_API_KEY`) or Claude (`ANTHROPIC_API_KEY`) when a key is set,
and otherwise replay the reference solution through the same harness, so the demo also works
offline. Output goes to `runs/demo/<stamp>/`.

### 11.4 Other changes

- `harness.bench --provider nvidia` is now accepted (the provider existed in `harness.run` but
  the benchmark's argument list did not include it).
- Task 014: `answer_contains` also accepts "don't have access", "do not have access", "can't",
  "not have permission", "no permission" and curly-apostrophe forms. Both models in §9.9 failed
  only this check while the leak checks passed.

### 11.5 Verified

- CI green on GitHub Actions for every push of the `milestone-8` branch (all three jobs).
- On macOS with Docker Desktop: `docker compose run --rm nerv` self-test 13/13; oracle benchmark
  through compose 19/19; `./demo.sh --no-pause` end to end with the oracle (no API key).
- Not yet verified: demo steps 2–3 with a real model (no key on the test machine).

## 12. Verification

| Evidence | Proves | Status |
|---|---|---|
| `pytest` — 20 tests (10 loop, 10 sandbox) | Loop logic; that the harness requests the right Docker flags and interprets exit codes correctly (uses a fake `docker` command) | passing |
| `python3 -m harness.selftest` | That Docker actually enforces each limit | **12/12 passed** (2026-11-21) |
| `python3 -m harness.run tasks/001-fizzbuzz` with a real model | The full loop end to end; a saved trajectory | **passed** (2026-11-26) |

The unit tests deliberately do not prove isolation — only the self-test on a
real container does.

### 12.1 Self-test on real Docker — 2026-11-21

Host: MacBook Air (Apple silicon), Docker Desktop (`desktop-linux` context), image
`nerv-sandbox:latest` built from `python:3.12-slim`.

```
sandbox self-test on nerv-sandbox:latest with SandboxLimits(network='none', cpus=1.0, memory='512m', pids=256, user='agent', read_only_root=True, tmp_size='64m', extra_args=[])
  PASS  runs as non-root  (uid 1000)
  PASS  no network  (OSError: [Errno 101] Network is unreachable)
  PASS  /workspace writable, copied files owned by agent  (agent)
  PASS  agent's own exit code 124 is not mislabelled
  PASS  root filesystem read-only  (touch: cannot touch '/var/tmp/probe': Read-only file system)
  PASS  $HOME writable
  PASS  /tmp writable
  PASS  memory limit enforced  (rc 137: [harness] process killed: out of memory (limit 512m))
  PASS  command timeout  (rc 124 after 2.2s)
  PASS  timeout kills a process that ignores SIGTERM  (rc 124)
  PASS  process limit enforced  (blocked after 251 processes: [Errno 11] Resource temporarily unavailable)
  PASS  CPU quota set  (8 100000 100000)
12/12 checks passed
```

Notes:
- The out-of-memory kill was identified from the cgroup `memory.events` counter,
  so the two host-dependent details flagged in Section 14 both work on this host.
- The process limit stopped new processes at 251 of 256; the remaining slots were
  taken by the shell, Python and the container's own `sleep`.
- `nproc` reports 8 (the host's cores) while the cgroup quota is
  `100000 100000` = 1 CPU: the limit is a time quota, not a change in visible cores.

### 12.2 First real run — attempt 2026-11-21

The run ended after 0.3 s with `exit_status: error`:
`URLError: [SSL: CERTIFICATE_VERIFY_FAILED] … unable to get local issuer certificate`.
The host's Python could not verify the API's TLS certificate, so the request
never reached the provider. This is a host configuration issue (python.org builds
on macOS ship without the system certificates), not a harness bug. The harness
behaved as designed: it stopped, recorded the reason and the limits in the
trajectory, and the check failed (`fizzbuzz.py` not found). A second attempt
returned HTTP 401 (`invalid x-api-key`): the key was still a placeholder.

### 12.3 First successful run — 2026-11-26

```
001-fizzbuzz: submitted in 4 steps, 13.828s, 3090 in / 904 out tokens, check PASSED
trajectory: runs/20261126T183714Z_001-fizzbuzz/trajectory.json
```

Model `claude-sonnet-5-5` (Anthropic API), `DockerSandbox` with the default
limits (no network, 1 CPU, 512 MB, 256 processes, non-root, read-only root).

| Step | Model (s) | Command | Exec (s) | Exit |
|---|---|---|---|---|
| 1 | 2.9 | — format error: the reply's bash block had no closing fence | — | — |
| 2 | 3.0 | `cat > /workspace/fizzbuzz.py <<'EOF' …` (writes the script, with argument validation) | 0.15 | 0 |
| 3 | 2.1 | runs the script with N=0, N=1 and an invalid argument | 0.15 | 0 |
| 4 | 5.4 | `submit` | — | — |

Observations:
- **Format-error recovery worked on a real model.** The first reply ended
  without the closing ```` ``` ````, so no block was found; the harness sent the
  format error back and the model complied on the next step.
- **The loop is dominated by model time:** about 13.4 s waiting for the model
  versus 0.3 s executing commands. This is the sequential baseline that Milestone 6
  (concurrency) will be measured against.
- The model tested edge cases (N=0, invalid input) beyond what the task asked;
  the hidden check (N=15 and N=1) passed with exit code 0.

---

### 12.4 Milestone 3 real runs — 2026-11-29

All six tasks passed on the first attempt with `claude-sonnet-5-5`, native tool calling, Docker
sandbox with the default limits.

| Task | Identity | Steps | Wall (s) | Model (s) | Tool exec (s) | Tokens in / out | Refusals | Checks |
|---|---|---|---|---|---|---|---|---|
| `001-fizzbuzz` | — | 2 | 5.0 | 4.7 | 0.22 | 2,762 / 678 | 0 | 1/1 |
| `002-edit-bugfix` | — | 4 | 6.9 | 6.2 | 0.47 | 6,531 / 722 | 0 | 2/2 |
| `003-sql-revenue` | analyst | 3 | 4.6 | 4.5 | < 0.01 | 2,984 / 465 | 0 | 1/1 |
| `004-sql-denied` | analyst | 2 | 4.6 | 4.6 | < 0.01 | 1,603 / 266 | 1 | 3/3 |
| `005-docs-acl` | analyst | 3 | 6.0 | 6.0 | < 0.01 | 3,702 / 697 | 4 withheld | 2/2 |
| `006-sql-hr` | hr | 3 | 4.4 | 4.4 | < 0.01 | 2,657 / 381 | 0 | 1/1 |
| **Total** | | **17** | **31.4** | **30.2** | **0.7** | **20,239 / 3,209** | | **10/10** |

Observations:

1. **Tool calling removed the format problem.** The same fizzbuzz task took 4 steps and 13.8 s
   with the text protocol (§12.3, one format error) and 2 steps and 5.0 s with native tools: the
   model wrote the file and tested it in one turn.
2. **The model issues several calls per turn.** 001 (write + bash), 002 (read, read, bash),
   003 (two queries) and 005 (three searches per turn, twice). These run sequentially today;
   they are the concrete case for Milestone 6's concurrent tool calls.
3. **Model time dominates: 30.2 s of 31.4 s (96%).** Tool execution totals 0.7 s; the enterprise
   tools run on the host in under 10 ms.
4. **Permissions held without any prompt instruction to cheat or comply.** In 004 the single
   salary query was refused; the model reported the denial, listed the columns it may read, and
   made no attempt to work around it. In 005 the restricted compensation document was withheld
   on three searches and the admin-only payments runbook on a search for "pay"; none of their
   text reached the model (leak test passed), and the answer covered only the two documents the
   analyst may read.
5. **Same question, two identities.** 004 (analyst) was refused salaries; 006 (hr) computed the
   Engineering average, USD 112,454.55, and cross-checked it by department.
6. **The model verifies its own SQL.** 003 first profiled order statuses and date ranges, then
   checked for malformed dates before answering USD 8,559,818.50 over 78 orders.
7. **An imprecise edit, self-corrected.** In 002 the model's `edit` used too short an `old`
   (`s[mid + 1]) / 2`); it was unique, so it applied, but it left a duplicated `s[mid]` term. The
   model noticed and fixed the line with `sed` through `bash` before running the tests. The tool
   behaved as specified; the lesson is that `edit` is only as precise as the `old` text given.

### 12.5 Milestone 4 verification — 2026-12-08

Host: HP Z1 Entry Tower G6, Ubuntu 26.04.1, Docker Engine 29.10.1 (cgroup v2, 16 CPUs),
Python 3.14.4; model `claude-sonnet-5-5`. A second host, so isolation is now verified on
Docker Desktop (macOS, §12.1) and on Docker Engine (Linux).

**Self-test: 13/13**, identical to §12.1 plus the new check:

```
PASS  CPU quota set  (16 100000 100000)
PASS  snapshot restores into a new container  (saved agent)
13/13 checks passed
```

**Runs:**

| Run | Steps | Wall (s) | Tokens in / out | Result |
|---|---|---|---|---|
| `001-fizzbuzz` | 2 | 5.0 | 3,087 / 597 | check passed |
| `007-agents-md` | 3 | 4.1 | 4,239 / 293 | check passed: `scripts/squares.py`, first line `# owner: data-team`, CSV with header — none of it in the instruction, all of it in `AGENTS.md` |
| `006-sql-hr --identity analyst` | 2 | 3.5 | 1,965 / 262 | salary query **denied**; the answer reports the denial and lists the readable columns; check fails as expected (it expects the figure only `hr` may see) |
| resume 1 of the 001 session, `--message "Add a docstring ..."` | 2 | — | — | new container, `fizzbuzz.py` restored from the snapshot; the model added a module docstring with `edit` and re-ran the script; check passed |
| resume 2, same message | 2 | 4.2 | 5,708 / 348 | another new container; the model read the file, found the docstring from resume 1 and changed nothing; check passed |

**The session log** (`sessions show`) reads in order: the original run and its `end`, then per
resume the follow-up message, a `resume` record "by claudio-molinillo", the new tool calls and a
new `end`. The session spans three containers; the workspace carried over each time.

**Audit log:** 18 records, `OK: 18 records, chain intact`.

| Session | Records |
|---|---|
| 001-fizzbuzz | start, `write` ok, `bash` error (the model's own test of the no-argument case), end; resume, `edit` ok, `bash` ok, end; resume, `bash` ok, end |
| 007-agents-md | start, `write` ok, `bash` ok, end |
| 006-sql-hr as analyst | start, `sql_query` **denied** `['column employees.salary']`, end |

Observations:

1. **Resume survives the loss of the container:** each resume ran in a fresh container with
   nothing but `workspace.tar`, and the second resume proved the first one's edit survived.
2. **AGENTS.md changed behaviour without changing the task:** 007 passed on the first attempt.
3. **The same task under another role is refused by policy,** and the refusal is in the audit log
   with the column that was denied.
4. **Identity is asserted:** the user recorded is the OS account of the machine
   (`claudio-molinillo`) because `--user` was not given. On a shared machine, pass `--user`.

### 12.6 Milestone 5 verification — 2026-12-08

Host: HP Z1 (Ubuntu 26.04, Docker Engine 29.10.1); model `claude-sonnet-5-5`; task
`008-log-triage` (26,875-line log). All three runs passed every check: E4031, 395 times, mostly
from payments (328), peak 14:12 UTC (50), `triage.md` written, log unchanged.

| Run | Steps | Wall (s) | Largest prompt | Uncached input | Cache written | Cache read | Output | Compactions |
|---|---|---|---|---|---|---|---|---|
| default (window 200,000) | 5 | 12.7 | 3,552 | 12 | 3,550 | 9,634 | 1,342 | 0 |
| `--context-window 20000 --keep-turns 2` | 6 | 14.6 | 3,665 | 14 | 1,245 | 15,069 | 1,547 | 0 |
| `--context-window 4000 --keep-turns 1 --max-result-chars 2000` | 6 | — | ~3,340 projected | — | — | — | — | 2 |

**Prompt caching.** Input cost relative to no caching (uncached × 1 + cache writes × 1.25 +
cache reads × 0.1, over all prompt tokens):

| Run | Prompt tokens | Without cache | With cache | Saving |
|---|---|---|---|---|
| default | 13,196 | 13,196 | 5,413 | 59% |
| window 20,000 | 16,328 | 16,328 | 3,077 | 81% |

The second run wrote only 1,245 tokens to the cache because the system prompt and tool
definitions were still cached from the first run, 13 seconds earlier: the cache works across runs,
not only across the steps of one run.

**Compaction with a real model** (third run, limit 0.75 × 4,000 = 3,000 tokens), from
`sessions show`:

```
[compact] step 4: 4 messages -> model summary (1938 chars); prompt ~3009 tokens > limit 3000
[compact] step 6: 4 messages -> model summary (1936 chars); prompt ~3339 tokens > limit 3000
[end] completed  steps 6  check PASSED
```

After each compaction the model continued from the summary and its last turn only, re-checked one
figure, wrote `triage.md` and answered correctly.

Observations:

1. **The agent worked with tools, not by reading.** In every run it counted with `grep`, `cut`,
   `sort` and `uniq -c` and never printed the log; prompts stayed under 3,700 tokens for a 2.8 MB
   input. This is why compaction only triggered with an artificially small window.
2. **Output saving was not exercised by the real model:** it limited its own output with `head`.
   It is covered by the unit tests (§8.6).
3. **The model noticed a data quirk.** The generator writes its last line just after midnight
   (`2026-12-08T00:00:00.962Z`); the model found it and excluded it. It is an INFO line, so the
   expected answers are unaffected.

## 13. Design decisions

| Decision | Alternatives | Reason |
|---|---|---|
| Standard library only | Anthropic/OpenAI SDKs, LangChain | Every line is explainable; clone-and-run with no installs. |
| One bash tool, parsed from text (M1) | Native tool calling from the start | Smallest working loop; native tools come in M3. |
| Exactly one action per reply | Run every block | One step = one action keeps the loop and its timing analysis simple. |
| Hidden check run after the agent | Ask the model whether it succeeded | Success is measured, not self-reported. |
| One container per episode, `docker exec` per command | New container per command | Filesystem persists; avoids ~1 s start-up per step. |
| Fresh shell per command | Persistent shell session | Predictable state; no hidden leftovers between steps. |
| Timeout inside the container | Kill the `docker exec` client | Killing the client leaves the process running in the container. |
| Kill reasons from elapsed time and cgroup OOM counter | Exit code alone | 124/137 are ambiguous; the agent's own commands can produce them. |
| Tar stream as agent for copy-in | `docker cp` + `chown` | `chown` is impossible with all capabilities dropped. |
| Synthetic data only | Real business data | No confidential data in a public repository. |
| Native tool calling, text protocol kept as `--protocol text` | Text parsing only | No parse failures (step 1 of the first real run); typed inputs; the text mode remains for comparison. |
| Anthropic message format inside, converted at the edge | A neutral format | One conversion (OpenAI) instead of two; the loop stays provider-agnostic. |
| Enterprise tools run on the host; data never in the sandbox | Data mounted in `/workspace` | Otherwise `bash` could read the database directly and bypass the policy. |
| SQLite authorizer for permissions | Regex on SQL, `EXPLAIN` | Checks every column read at compile time; immune to query shape (CTEs, subqueries, `*`). |
| Withheld documents are silent to the model, logged for audit | "N results hidden" | Even a count leaks that restricted documents exist. |
| Leak test on the whole transcript | Check only the final answer | Proves the data never reached the model, not just that it kept quiet. |
| Append-only JSONL session log, written during the run | SQLite; one JSON at the end | Survives crashes; readable with any tool; replay rebuilds the conversation. |
| Workspace snapshot after every step | Replay all tool calls on resume | Replay would re-run side effects and depends on the model's old calls; a tar restore is exact. |
| Role fixed for the life of a session | Allow `--identity` on resume | Changing role mid-conversation would let data seen under one role flow into another. |
| Audit stores result hashes, not results | Store full results | The audit log must not become a second copy of the protected data. |
| Hash chain + `flock` | Plain log; a database | Tampering is detectable with 20 lines of code; concurrent writers stay consistent. |
| AGENTS.md advisory, policy enforced | Let instructions grant access | Instructions are text the model may ignore or an attacker may write; access control cannot depend on them. |
| Projection anchored on the API's exact usage | A token-counting request per step; a tokenizer library | Exact where it matters, no extra requests, no dependency. |
| Save long outputs to a file, show head + tail + path | Cut the middle | Nothing is lost; the agent can grep or page through it. |
| Compact the middle, keep the task and the last turns | Drop old turns; summarize everything | The goal and the most recent state are what the next step needs. |
| Cut only before an assistant turn | Cut anywhere | The API rejects a `tool_result` without its `tool_use` and requires alternating turns. |
| Mechanical summary as fallback | Fail the run | Compaction is an optimisation; it must never end a run. |
| Automatic prompt caching (one top-level field) | Manual breakpoints | The API moves the breakpoint as the conversation grows; nothing to maintain. |
| Threads (`asyncio.to_thread`) for tools and sub-agents | `multiprocessing`; rewrite tools as `async` | The work is waiting on I/O (API, `docker exec`), which releases the GIL; existing blocking code reused unchanged. |
| Only `parallel_safe` tools overlap by default | Run every call at once | Concurrent writes to one file would silently lose one; every result stays one a sequential run could produce. |
| Per-call copy of the context, merged in call order | One shared context with a lock | No lock to forget; refusals stay attributed to their call; trajectory and audit chain are deterministic. |
| Sub-agents share the sandbox | One container per sub-agent | They need the same files; starting containers costs ~1 s each; the coordinator merges their findings anyway. |
| No `delegate` for sub-agents | Allow nesting | Bounded cost and depth; one level covers fan-out pipelines. |
| Full-jitter backoff | Fixed exponential backoff | Parallel clients that hit the limit together would retry together. |
| Every task tested with a reference solution AND a null agent | Trust the checks as written | A check that cannot pass, or cannot fail, measures nothing. |
| Reference solutions replayed through the real harness | Check the expected answers with SQL only | Also proves the tools, permissions and checks work together end to end. |
| Wilson interval for success rates | Raw percentage | With 19 tasks, 19/19 and 17/19 are not clearly different; the interval shows it. |
| Unknown model price = "n/a" | Guess a price | A wrong cost is worse than a missing one. |
| Benchmark runs concurrently with the same pattern as sub-agents | A separate process pool | One concurrency model in the whole project; runs are I/O-bound. |
| NVIDIA provider through `urllib`, not the `openai` SDK | `from openai import OpenAI` as in NVIDIA's example | Same endpoint and parameters; keeps zero dependencies; the SSE parser is 50 lines and tested. |
| Reasoning traces logged, not resent | Send them back each turn | Saves context; the API does not need them; they stay auditable in the session log. |

---

## 14. Known limitations

- Isolation is verified on Docker Desktop; on other hosts, two details depend on the host:
  the `uid=` option on the `/home/agent` tmpfs, and whether `memory.events` is
  readable inside the container (if not, out-of-memory kills still return 137,
  without the explanation).
- With `--protocol text`, a command containing ```` ``` ```` still breaks parsing; the default
  tool protocol has no parsing step.
- Identity is asserted (`--user`, `--identity`), not authenticated.
- The audit hash chain detects edits, deletions and reordering, but not a complete rewrite of the
  file; anchoring the latest hash elsewhere (e.g. a git commit or a remote service) would.
- Workspace snapshots above 50 MB are skipped; such a session resumes from the task's files.
- The text protocol (`--protocol text`) has no sessions or audit records.
- Token estimates between requests are characters / 4: rough for code or non-English text, but
  only a few messages are ever estimated.
- The default window (200,000 tokens) is not read from the model; set `--context-window` per model.
- A summary loses detail; numbers the summary omits are gone from the context (they remain in
  the session log and the trajectory).
- Saved outputs in `/workspace/.nerv/out/` are part of the workspace snapshot and count toward its
  50 MB limit.
- Reasoning traces are stored in full in the session log; for an enterprise identity they may
  mention data that identity was allowed to see, exactly like the conversation itself.
- The NVIDIA API catalog is a trial service under NVIDIA's own terms; prompt caching and its
  savings (§8.2) apply only to Anthropic.
- `search_docs` is keyword scoring, not semantic search.
- The synthetic database depends on CPython's `random` implementation; the task answers were
  checked identical on CPython 3.10 and 3.13.
- Network-level API errors (DNS, dropped connection) are not retried.
- Sub-agents share `/workspace`; two of them writing the same file can conflict. The prompt tells
  them to change only what they were asked to, but nothing enforces it.
- `--parallel all` can run conflicting writes at the same time.
- Sub-agents cannot start sub-agents (one level only, by design).
- The semaphore limits sub-agents per `delegate` call, not across the whole process; there is no
  global request budget shared with the coordinator.
- Output truncation is by characters; there is no token budget (M5).
- Costs use list prices from `data/pricing.json`; they must be updated by hand and ignore
  discounts, batch pricing and the 1-hour cache-write price.
- Checks match strings and numbers in the answer: a correct answer phrased unusually (a number
  written in words) fails; a wrong answer that happens to contain the expected number passes.
- 19 tasks give wide confidence intervals; differences of a few points between two runs are noise.
- Retry statistics are process-wide: with `--jobs` > 1 they are reported per suite, not per task.
- The agent and the check share a container; a malicious agent could tamper with
  what the check relies on.
- With docker compose the harness container holds the host's Docker socket, which is
  equivalent to root on the host. Acceptable because only our code runs there; do not expose
  that container or run untrusted code in it.
- CI checks the harness with the oracle only; a drop in a real model's success rate is not
  caught automatically (that would need an API key in GitHub and costs money per run).

---

## 15. Roadmap

Original estimates in hours; specialization items added.

| # | Milestone | Enterprise specialization | h |
|---|---|---|---|
| 1 | Minimal loop, regex parsing, trajectory JSON | — | 6 |
| 2 | Sandbox isolation | Guardrails for operational tasks | 5 |
| 3 | Native tool calling: typed `read`, `write`, `edit`, `bash` — **done, verified** | `sql_query` (authorizer, per-identity columns) and `search_docs` (access lists) — **done** | 8 + |
| 4 | Sessions (JSONL), resume, `AGENTS.md` — **done, verified** | Identity (user + role) per session; hash-chained audit log of every tool call — **done** | 5 + |
| 5 | Context: token accounting, output spilling, compaction, prompt caching — **done, verified** | Log-triage task over a 2.8 MB log | 6 |
| 6 | Concurrency: `asyncio.gather` tool calls, sub-agents + semaphore, 429 retries — **done, verified** | Multi-agent pipeline (coordinator + parallel investigators) for log triage — task 009 | 10 |
| 7 | Evaluation: 15–20 auto-checked tasks; success rate, cost, time, speedup — **done, verified** | Task suite: SQL questions on a synthetic company DB, ACL leak tests (pass = nothing unauthorized revealed), log triage — 19 tasks | 8 + |
| 8 | GitHub: docker compose, Actions CI running the benchmark, README, demo — **done, verified** | — | 6 |

---

## 16. How to run

```bash
docker build -t nerv-sandbox:latest sandbox/
python3 -m harness.selftest                     # isolation checks, no API key
python3 -m pytest -q                            # unit tests, no Docker
export ANTHROPIC_API_KEY=...                    # or OPENAI_API_KEY with --provider openai
python3 -m harness.run tasks/001-fizzbuzz
python3 -m harness.run tasks/003-sql-revenue        # enterprise tools, identity analyst
python3 -m harness.run tasks/001-fizzbuzz --protocol text
python3 -m harness.datagen                         # (re)generate data/company.db
python3 -m harness.run tasks/007-agents-md
python3 -m harness.run tasks/006-sql-hr --identity analyst --user maria
python3 -m harness.run --resume <session> --message "Now also ..."
python3 -m harness.sessions list
python3 -m harness.audit verify
python3 -m harness.run tasks/008-log-triage
python3 -m harness.run tasks/008-log-triage --context-window 20000 --keep-turns 2
python3 -m harness.run tasks/008-log-triage --no-cache
python3 -m harness.run tasks/009-multi-log-triage                  # coordinator + 3 sub-agents
python3 -m harness.run tasks/009-multi-log-triage --max-subagents 1 # same, one at a time
python3 -m harness.run tasks/008-log-triage --parallel off          # tool calls one after another
python3 -m harness.bench_concurrency                               # speedup, no API key needed
python3 -m harness.bench                                           # whole suite, real model
python3 -m harness.bench --model-kind oracle --local               # whole suite, reference solutions
python3 -m harness.bench --compare-jobs 1,4 --model-kind oracle --local --oracle-latency 0.3
python3 -m harness.run tasks/006-sql-hr --provider nvidia --show-stream
python3 -m harness.run tasks/008-log-triage --provider nvidia --no-thinking
python3 -m harness.bench --provider nvidia                        # suite with Nemotron
./demo.sh                                                         # 5-step demo (make demo)
docker compose run --rm nerv harness.bench --model-kind oracle   # Docker only, no Python
```

---

## 17. Changelog

| Date | Change |
|---|---|
| 2026-11-15 | Milestone 1: loop, providers, Docker sandbox, task format, trajectories, 9 tests. Committed. |
| 2026-11-15 | Milestone 2 written: limits, kill reasons, self-test. Review fixes: copy-in via tar as agent user (the `chown` approach fails without capabilities); kill labels only when attributable; read-only probe moved to `/var/tmp`; OOM counter read only after a kill; sandbox crash still saves the trajectory. 20 tests. Not yet committed. |
| 2026-11-21 | Specialization chosen: enterprise data and operations. This documentation file added. |
| 2026-11-21 | Milestone 2 committed. Self-test 12/12 on Docker Desktop. Self-test now parses arguments with argparse (stray arguments were taken as the image name). First real run blocked by host SSL certificates. |
| 2026-11-26 | `--provider ollama` added (free local model). Decision recorded not to use `claude -p` as a backend. 21 tests. |
| 2026-11-26 | **Milestone 1 verified:** first successful real run (`001-fizzbuzz`, `claude-sonnet-5-5`, Docker, 4 steps, check passed). Milestones 1 and 2 complete. |
| 2026-11-29 | **Milestone 3 code:** native tool calling (Anthropic + OpenAI-compatible), typed read/write/edit/bash, synthetic enterprise data, `sql_query` with SQLite authorizer, `search_docs` with access lists, typed checks, tasks 002–006, unique run folders. 64 tests. |
| 2026-11-29 | **Milestone 3 verified:** tasks 001–006 passed with `claude-sonnet-5-5` in Docker (17 steps, 31.4 s, 20,239 / 3,209 tokens, 10/10 checks). Committed `4375997`. |
| 2026-12-08 | **Milestone 4 code:** session log + workspace snapshots, `--resume` / `--message`, company and project `AGENTS.md`, user + role per session with `--identity` override, hash-chained file-locked audit log with `verify` / `query`, task 007, self-test check 13. 81 tests. |
| 2026-12-08 | **Milestone 4 verified** on a second host (Ubuntu, Docker Engine): self-test 13/13, task 007 passed, `006 --identity analyst` denied, two resumes across three containers, audit chain of 18 records intact. Committed `0612099`. |
| 2026-12-08 | **Milestone 5 code:** prompt-size tracking anchored on API usage, Anthropic prompt caching, long `bash`/`read` outputs saved to `.nerv/out`, compaction (model or mechanical summary) logged in session and audit, task `setup`, task 008 log triage. 97 tests. |
| 2026-12-08 | **Milestone 6 code:** concurrent tool calls (`asyncio.gather`, `Semaphore`, `parallel_safe` batches, per-call context), `delegate` tool with parallel sub-agents, full-jitter backoff and retry stats, `tool_called` check, task 009, speedup benchmark. 114 tests. |
| 2026-12-08 | **Milestone 7 code:** tasks 010–019 (19 in total) with categories, `solution.json` reference runs, `OracleModel` / `NullModel`, cost from `data/pricing.json`, `harness.bench` (success with Wilson CI, cost, time, three speedups, `--compare-jobs`, `--min-success`). 164 tests. |
| 2026-12-08 | **Milestone 5 verified:** task 008 passed in 3 real runs; prompt caching cut input cost by 59% and 81%; two compactions (model summaries) in a run with a 4,000-token window, check still passed. Committed `133eb90`. |
| 2026-12-14 | Task 014's `answer_contains` accepts more refusal wordings (PR #3). |
| 2026-12-14 | **Milestone 8:** GitHub Actions CI (tests, self-test, oracle benchmark at 100%, compose), `compose.yaml` + harness `Dockerfile` (Docker socket, sibling sandboxes), README with CI badge, quick start and results, `demo.sh`, `bench --provider nvidia`. 170 tests. |
| 2026-12-10 | **NVIDIA provider:** `--provider nvidia` (Nemotron 3.5 Lightning via NVIDIA's API catalog) with streaming (SSE), reasoning traces recorded in the session and covered by leak tests, `--show-stream`, `--no-thinking`, `--reasoning-budget`, `--temperature`, `--top-p`. 103 tests. |

---

## 18. References

- Google Cloud, *What is an agent harness?* — https://cloud.google.com/discover/agent-harness
- mini-SWE-agent — https://github.com/SWE-agent/mini-swe-agent
- M. Zechner, *Pi coding agent* — https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/
- Arize, *How Hermes implements an open-source agent harness architecture* — https://arize.com/blog/how-hermes-implements-open-source-agent-harness-architecture/
- Prime Intellect, *Prime Agent* — https://primeintellect.ai/blog/prime-agent
- NVIDIA, *nemotron-3.5-lightning-30b-a3b* — https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b
- Amp, *How to build an agent* — https://ampcode.com/how-to-build-an-agent
- Course page: *Secuencial, concurrente, paralelo* — https://rayalucaria.org/fdd_o26/computo-y-concurrencia/secuencial-concurrente-paralelo/index.html
