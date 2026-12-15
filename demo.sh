#!/usr/bin/env bash
# Milestone 8 demo: the harness in 5 steps, about 1-2 minutes. Needs Docker running.
#
#   ./demo.sh              pauses before each step (press Enter), for a live presentation
#   ./demo.sh --no-pause   runs straight through
#
# Steps 2 and 3 use a real model when a key is set (in .env or the shell):
# NVIDIA_API_KEY (free, Nemotron) first, then ANTHROPIC_API_KEY. Without a key they replay
# the reference solution (oracle) through the same harness, so the demo works offline too.
set -euo pipefail
cd "$(dirname "$0")"

PAUSE=1
[[ "${1:-}" == "--no-pause" || ! -t 0 ]] && PAUSE=0

if [[ -x .venv/bin/python ]]; then PY=.venv/bin/python; else PY=python3; fi
if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
  echo "Needs Python 3.10 or newer ($PY is older). Or use: docker compose run --rm nerv ..." >&2
  exit 1
fi
if [[ -f .env ]]; then set -a; source .env; set +a; fi

PROVIDER=""
if [[ -n "${NVIDIA_API_KEY:-}" ]]; then PROVIDER=nvidia
elif [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then PROVIDER=anthropic; fi

OUT="runs/demo/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT"

step() {
  printf '\n\033[1;36m━━━ %s ━━━\033[0m\n\033[2m%s\033[0m\n' "$1" "$2"
  if [[ $PAUSE == 1 ]]; then read -r -p "(Enter) " _; fi
}

# Steps 2 and 3: a real model if there is a key, otherwise the oracle. Prints the audit log path.
agent() {   # agent TASK_DIR NAME
  if [[ -n "$PROVIDER" ]]; then
    "$PY" -m harness.run "$1" --provider "$PROVIDER" --runs "$OUT/$2" >&2
    echo "$OUT/$2/audit.jsonl"
  else
    "$PY" -m harness.bench --model-kind oracle --tasks "$(basename "$1" | cut -c1-3)" --out "$OUT/$2" >&2
    ls "$OUT/$2"/*/runs/audit.jsonl
  fi
}

echo "NERV demo · model for steps 2-3: ${PROVIDER:-oracle (no API key found)} · output: $OUT"

step "1/5  The sandbox is really closed" \
     "Every command the AI writes runs in a Docker container: no network, memory/CPU/process limits, timeouts."
docker build -q -t nerv-sandbox:latest sandbox/ >/dev/null
"$PY" -m harness.selftest

step "2/5  An agent answers a business question" \
     "Task 003: total revenue in Q3 2025. The agent queries the company database with sql_query (as 'analyst')."
agent tasks/003-sql-revenue sql >/dev/null

step "3/5  Access control: HR may not see sales" \
     "Task 014: same kind of question, but as 'hr'. The harness blocks the query; the audit log records it."
LOG=$(agent tasks/014-hr-denied-revenue acl)
echo
"$PY" -m harness.audit --log "$LOG" query --outcome denied
"$PY" -m harness.audit --log "$LOG" verify

step "4/5  Concurrency: why parallel is faster" \
     "Simulated API latency. Tool calls with asyncio.gather + Semaphore; sub-agents limited by a semaphore."
"$PY" -m harness.bench_concurrency

step "5/5  The exam: 19 auto-checked tasks" \
     "Reference solutions through the real harness and Docker, 4 tasks at a time. Must be 19/19 (CI checks this)."
"$PY" -m harness.bench --model-kind oracle --jobs 4 --min-success 1.0 --out "$OUT/bench"

printf '\n\033[1;32m✓ Demo finished.\033[0m Everything is in %s\n' "$OUT"
