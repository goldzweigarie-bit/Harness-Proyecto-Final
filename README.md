# NERV — an agent harness from scratch

**English** | [Español](README.es.md)

[![CI](https://github.com/goldzweigarie-bit/Harness-Proyecto-Final/actions/workflows/ci.yml/badge.svg)](https://github.com/goldzweigarie-bit/Harness-Proyecto-Final/actions/workflows/ci.yml)

**Interactive project page:** https://goldzweigarie-bit.github.io/Harness-Proyecto-Final/

*Proyecto Final Fuentes de Datos* (ITAM, Fall 2026). A coding-agent harness written from
scratch in Python (standard library only): an LLM loop, a Docker sandbox, and —
in later milestones — native tool calling, sessions, context compaction,
concurrent tool calls / parallel subagents, and an automatic benchmark.

**Specialization: enterprise data and operations** — validated SQL access,
access-controlled document retrieval, log triage, and multi-agent pipelines.

Full documentation of everything built so far, design decisions and status:
[`docs/DOCUMENTATION.md`](docs/DOCUMENTATION.md).

## Layout

```
harness/        the harness
  agent.py      the loops: native tool calling (default) and the Milestone 1 text protocol
  models.py     Anthropic + OpenAI-compatible providers (urllib), tool-call conversion, ScriptedModel
  tools.py      typed tools read / write / edit / bash, input validation, path confinement
  enterprise.py sql_query (SQLite authorizer, per-identity columns) and search_docs (access lists)
  checks.py     typed task checks, including the leak test transcript_excludes
  datagen.py    generates the synthetic company database
  sessions.py   session log (session.jsonl), workspace snapshots, resume; `list` / `show`
  audit.py      hash-chained audit log of every tool call; `verify` / `query`
  instructions.py  loads company and project AGENTS.md into the system prompt
  context.py    prompt-size tracking and compaction of long conversations
  concurrency.py  runs the tool calls of one turn at the same time (asyncio.gather + Semaphore)
  subagents.py  the `delegate` tool: parallel sub-agents under a semaphore, answers merged
  bench_concurrency.py  measures the speedup (simulated latency, no API key or Docker)
  bench.py      Milestone 7 benchmark: success rate, cost, time, speedup over the task suite
  pricing.py    cost in USD from token usage (prices in data/pricing.json)
  sandbox.py    DockerSandbox (docker run + docker exec, with limits), LocalSandbox (tests only)
  selftest.py   checks against a real container that every limit is enforced
  tasks.py      task loader
  run.py        CLI: run one task, evaluate its checks, save the trajectory
data/           policy.json (identities), docs/ (documents with access lists), AGENTS.md (company rules),
                company.db (generated)
sandbox/        Dockerfile for the image commands run in
Dockerfile      image of the harness itself (for docker compose)
compose.yaml    runs the harness in a container; it starts sandboxes through the Docker socket
.github/workflows/ci.yml  CI: tests, sandbox self-test, oracle benchmark, compose
tasks/          one directory per task: task.json (+ optional files/)
tests/          pytest, no network or Docker needed
runs/           sessions and audit.jsonl (git-ignored)
```

## Quick start

### Demo

`./demo.sh` (or `make demo`) shows the harness in 5 steps in about a minute:
sandbox self-test, an agent answering a SQL question, HR being denied sales data (with the
audit log), the concurrency speedup, and the 19-task benchmark. It pauses before each step;
`--no-pause` runs straight through. With `NVIDIA_API_KEY` or `ANTHROPIC_API_KEY` set, steps 2–3
use that model; without a key they replay the reference solution, so the demo also works offline.

### With Docker only (docker compose)

Nothing else to install. Put your API key in `.env` (copy `.env.example`) for real models.

```bash
docker compose run --rm nerv                                          # sandbox isolation self-test
docker compose run --rm nerv harness.bench --model-kind oracle        # all 19 tasks, no API key
docker compose run --rm nerv harness.run tasks/003-sql-revenue        # one task, real model
docker compose run --rm nerv harness.bench --provider nvidia          # benchmark with Nemotron
```

The harness container gets the host's Docker socket so it can start one sandbox per task next
to it. Only the harness (our code) has that access; the sandboxes, where the model's commands
run, do not. Results are written to `./runs`.

### With Python 3.10+

```bash
docker build -t nerv-sandbox:latest sandbox/
export ANTHROPIC_API_KEY=sk-ant-...        # or OPENAI_API_KEY + --provider openai
python3 -m harness.run tasks/001-fizzbuzz
python3 -m harness.run tasks/003-sql-revenue
```

Tasks: `001-fizzbuzz`, `002-edit-bugfix` (general tools); `003-sql-revenue`, `004-sql-denied`,
`006-sql-hr` (governed SQL as `analyst` or `hr`); `005-docs-acl` (access-controlled documents).
`007-agents-md` passes only if the agent follows the project's `AGENTS.md`.
`008-log-triage` asks for the cause of an error spike in a 2.8 MB synthetic log.
`009-multi-log-triage` needs a coordinator that delegates one sub-agent per log file.
`010`–`019` (Milestone 7) add SQL questions, access tests, documents, a CSV report and a parser.
Every task has a reference solution (`solution.json`) and a `category`.
`--protocol text` runs the Milestone 1 text protocol instead of native tool calling.

Sessions, identity and audit:

```bash
python3 -m harness.run tasks/006-sql-hr --identity analyst --user maria
python3 -m harness.run --resume <session> --message "Now also ..."
python3 -m harness.sessions list
python3 -m harness.audit query --outcome denied
python3 -m harness.audit verify
```

Context: every run reports its largest prompt and the cached tokens. Long `bash`/`read` outputs
are saved to `/workspace/.nerv/out/`; above 75% of `--context-window` the conversation is
compacted (`--compaction model|mechanical|off`, `--keep-turns`). `--no-cache` disables
Anthropic prompt caching.

Output looks like:

```
001-fizzbuzz: submitted in 4 steps, 21.3s, 9120 in / 610 out tokens, check PASSED
trajectory: runs/20261115T160102Z_001-fizzbuzz/trajectory.json
```

Other providers: `--provider openai --model gpt-4.1-mini`; any OpenAI-compatible
server (OpenRouter, Gemini, vLLM) works by setting `OPENAI_BASE_URL`.

Free and offline: `--provider ollama` uses a local model through
[Ollama](https://ollama.com) (`ollama pull qwen2.5-coder:7b` first). No key, no
credits. Override the model with `--model` or `OLLAMA_MODEL`.

NVIDIA: `--provider nvidia` runs `nvidia/nemotron-3.5-lightning-30b-a3b` through NVIDIA's API
catalog (set `NVIDIA_API_KEY`). The answer is streamed; `--show-stream` prints the model's
reasoning and text live, `--no-thinking` turns reasoning off.

Run the tests: `python3 -m pytest -q` (no Docker needed)

Check the sandbox's isolation against real Docker (no API key needed):

```bash
python3 -m harness.selftest
```

## Concurrency (Milestone 6)

The tool calls of one turn run at the same time: reading tools (`read`, `sql_query`,
`search_docs`) together, writing tools (`write`, `edit`, `bash`) alone, always in the model's order.
A task with the `delegate` tool lets the agent start sub-agents that work in parallel, at most
`--max-subagents` (default 3) at once; their answers come back merged. Rate-limit retries use
randomized backoff so parallel agents do not retry in lockstep.

```bash
python3 -m harness.run tasks/009-multi-log-triage                    # coordinator + 3 sub-agents
python3 -m harness.run tasks/009-multi-log-triage --max-subagents 1   # one at a time, for comparison
python3 -m harness.run tasks/008-log-triage --parallel off            # tool calls one after another
python3 -m harness.bench_concurrency                                 # speedup table, no API key
```

## Benchmark (Milestone 7)

```bash
python3 -m harness.bench                                    # all 19 tasks, real model, Docker
python3 -m harness.bench --tasks 003,01 --repeat 3 --jobs 4 # some tasks, 3 runs each, 4 at a time
python3 -m harness.bench --model-kind oracle --local        # reference solutions: must be 19/19
python3 -m harness.bench --model-kind null --local          # agent that does nothing: must be 0/19
python3 -m harness.bench --compare-jobs 1,4 --model-kind oracle --local --oracle-latency 0.3
```

Reports success rate (with a 95% confidence interval) per task and category, cost in USD
(`data/pricing.json`), time (mean, median, p95) and speedup, in `runs/bench/<stamp>/report.md`.

### Results (2026-12-13)

Same 19 tasks, Docker sandbox, one run per task, `--jobs 1`.

| | Claude Sonnet 5.5 | Nemotron 3.5 Lightning (NVIDIA) |
|---|---|---|
| Success | **18/19 (94.7%)**, 95% CI 75.4%–99.1% | 13/19 (68.4%), 95% CI 46.0%–84.6% |
| Suite time | 137 s | 317 s |
| Cost | $0.27 | n/a (no price in `data/pricing.json`) |

Measured before the fix to task 014's check, which both models failed only on the wording check (`answer_contains`); the leak checks passed.
Failures and details: [`docs/DOCUMENTATION.md`](docs/DOCUMENTATION.md), section 9.9.

CI runs the benchmark with the oracle on every push (must be 19/19), so a broken task or
harness change shows up as a red build.

## Sandbox isolation (Milestone 2)

Each episode gets one container started with:

| Setting | Flag | Default |
|---|---|---|
| No network | `--network none` | on (`--network bridge` to allow) |
| CPU quota | `--cpus` | 1.0 |
| Memory, no swap | `--memory` = `--memory-swap` | 512m |
| Process limit | `--pids-limit` | 256 |
| Non-root user | `--user agent` (uid 1000) | on |
| No Linux capabilities | `--cap-drop ALL`, `no-new-privileges` | on |
| Read-only root filesystem | `--read-only` + tmpfs `/tmp`, `$HOME`; volume `/workspace` | on |
| Per-command timeout | `timeout -k 5 N` inside the container | 60 s (`--timeout`) |

Override per run: `python3 -m harness.run tasks/001-fizzbuzz --memory 1g --cpus 2 --network bridge`.
The limits used are saved in each trajectory under `"limits"`.

When a command is killed, the agent is told why: a timeout comes back as exit code
124 with `[harness] command timed out after Ns`; an out-of-memory kill comes back as
137 with `[harness] process killed: out of memory`, detected from the container's
cgroup `memory.events` counter.

## How the loop works (Milestone 1)

1. The task instruction is the first user message; the system prompt asks for
   reasoning plus exactly one ```bash block per reply.
2. The harness extracts the block with a regex. Zero or several blocks → a
   format-error message goes back to the model and the step counts.
3. The command runs via `docker exec … timeout N bash -lc "<cmd>"` in a container
   that lives for the whole episode (filesystem persists, shell state does not).
4. `<returncode>` and `<output>` go back as the next user message.
5. The episode ends on `submit`, at the step limit, or on an API error.
6. The task's `check` command runs in the same container; exit 0 = pass.
7. Everything — messages, per-step timings, tokens, check result — is written to
   `runs/<timestamp>_<task>/trajectory.json`.

## Task format

```json
{
  "id": "001-fizzbuzz",
  "instruction": "what the agent should do",
  "check": "shell command; exit 0 means the task was solved",
  "max_steps": 15
}
```

## Milestones

- [x] 1. Minimal loop + API, regex action parsing, trajectory JSON
- [x] 2. Docker hardening (`--network none`, CPU/mem limits, timeouts)
- [x] 3. Native tool calling with typed read/write/edit/bash, `sql_query`, `search_docs`
- [x] 4. Sessions (JSONL), resume, AGENTS.md, identity, hash-chained audit log
- [x] 5. Context: token accounting, output spilling, compaction, prompt caching
- [x] 6. Concurrency: `asyncio.gather` tool calls, subagents + Semaphore, 429 retries
- [x] 7. Evaluation: 15–20 auto-checked tasks; success rate, cost, time, speedup
- [x] 8. GitHub: docker compose, Actions CI running the benchmark, demo

## License

[MIT](LICENSE) · [Spanish translation](LICENSE.es.md)
