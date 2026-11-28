#!/bin/sh
# Waits until a notebook leaves QUEUED/RUNNING, then downloads the small result files of a gate run.
# usage: sh tools/wait_kernel.sh <slug> <dir> [poll seconds]
cd "$(dirname "$0")/.." || exit 1
slug=$1; dir=$2; P=${3:-180}; i=0
while [ $i -lt 600 ]; do
  st=$(.venv/bin/kaggle kernels status "rishadsy/$slug" 2>&1 | tail -1)
  case "$st" in *COMPLETE*|*ERROR*|*CANCEL*) break;; esac
  i=$((i+1)); sleep "$P"
done
echo "$(date -u +%m-%dT%H:%MZ) $st"
sh tools/fetch_out.sh "$slug" "$dir" 'gate_summary|task_results|summary\.json|probe' | head -1
