#!/bin/sh
# Exits when a watched Kaggle run changes state: either gate leaves its current status, or TPU quota use stops rising
# (the status API kept saying QUEUED for a TPU session that was running, so quota use is the signal there).
# usage: sh tools/wait_change.sh [poll seconds, default 300]
cd "$(dirname "$0")/.." || exit 1
P=${1:-300}
snap() { for s in g4-gate g4-gate-b; do .venv/bin/kaggle kernels status rishadsy/$s 2>&1 | tail -1 | sed 's/.*Status\.//; s/"//'; done | tr '\n' ' '; }
tpu() { .venv/bin/python tools/quota.py 2>/dev/null | sed -n 2p | sed 's/.*used \([0-9.]*\) h.*/\1/'; }
s0=$(snap); t0=$(tpu); flat=0; i=0
echo "$(date -u +%m-%dT%H:%MZ) start: gates $s0| tpu $t0 h"
while [ $i -lt 400 ]; do
  sleep "$P"; i=$((i+1))
  s1=$(snap); t1=$(tpu)
  if [ "$s1" != "$s0" ]; then echo "$(date -u +%m-%dT%H:%MZ) gates: $s0-> $s1| tpu $t1 h"; exit 0; fi
  if [ "$t1" = "$t0" ]; then flat=$((flat+1)); else flat=0; fi
  if [ $flat -ge 2 ] && [ "$TPU_DONE" != "1" ]; then echo "$(date -u +%m-%dT%H:%MZ) tpu use flat at $t1 h (session ended?); gates $s1"; exit 0; fi
  t0=$t1
done
