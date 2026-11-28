#!/usr/bin/env bash
# Run swegemma's eval locally against E4B on the Mac, in Docker (Colima), through the parity proxy.
#
#   scripts/run_local_eval.sh <bundle> <tasks.jsonl> <snapshots_dir> <task_id> [more task_ids...]
#
# Needs: `colima start --vm-type vz --vz-rosetta` (task wheels are linux/amd64), the sandbox image
#   docker build --platform linux/amd64 -f docker/Dockerfile.public.local -t swebench-sandbox:latest data/competition
# and scripts/serve_e4b.sh running (llama-server :8080 + proxy :8001).
# Limits mirror the bundle's eval_config.yaml, but local decode is ~6x slower than the scorer,
# so --max-time-minutes is scaled up; use the run for mechanism checks, not for timing.
set -euo pipefail
cd "$(dirname "$0")/.."

BUNDLE=$1; TASKS=$2; SNAPS=$3; shift 3
STAMP=$(date +%Y%m%dT%H%M%S)
OUT=runs/local/$(basename "$BUNDLE")/$STAMP
mkdir -p "$OUT"

curl -sf http://127.0.0.1:8001/health >/dev/null || { echo "proxy not up: run scripts/serve_e4b.sh first" >&2; exit 1; }

# The harness finds sandbox/setup.py via KAGGLE_SANDBOX_DIR, and the task wheels in <tasks dir>/wheels.
TASKS_DIR=$(cd "$(dirname "$TASKS")" && pwd)
[ -e "$TASKS_DIR/wheels" ] || ln -s "$PWD/data/competition/wheels" "$TASKS_DIR/wheels"

KAGGLE_SANDBOX_DIR=$PWD/data/competition/sandbox \
OPENAI_BASE_URL=http://127.0.0.1:8001/v1 OPENAI_API_KEY=local \
.venv/bin/swegemma eval \
  --tasks "$TASKS" --snapshots-dir "$SNAPS" \
  --submission-dir "$BUNDLE" --results-dir "$OUT" \
  --sandbox docker --image swebench-sandbox:latest \
  --max-tool-calls 24 --timeout-seconds 240 --max-time-minutes 30 \
  --display single --task-ids "$@" 2>&1 | tee "$OUT/console.log"

echo "results: $OUT"
