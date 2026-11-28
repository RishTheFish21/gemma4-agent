#!/bin/sh
# Waits for a queued TPU session to start (TPU quota use rises) and to end (final status, or use flat for 3 polls),
# then fetches its logs and summaries. The status API alone is not reliable for TPU sessions.
# usage: sh tools/wait_tpu.sh <slug> <dir> [poll seconds, default 600]
cd "$(dirname "$0")/.." || exit 1
slug=$1; dir=$2; P=${3:-600}
tpu() { .venv/bin/python tools/quota.py 2>/dev/null | sed -n 2p | sed 's/.*used \([0-9.]*\) h.*/\1/'; }
st() { .venv/bin/kaggle kernels status "rishadsy/$slug" 2>&1 | tail -1 | sed 's/.*Status\.//; s/"//'; }
base=$(tpu); t0=$base; started=0; flat=0; i=0
echo "$(date -u +%m-%dT%H:%MZ) waiting for $slug: tpu $base h, $(st)"
while [ $i -lt 700 ]; do
  sleep "$P"; i=$((i+1)); t1=$(tpu); s=$(st)
  [ -z "$t1" ] && continue
  case "$s" in *COMPLETE*|*ERROR*|*CANCEL*) echo "$(date -u +%m-%dT%H:%MZ) status $s, tpu $t1 h"; break;; esac
  if [ $started = 0 ]; then
    if [ "$t1" != "$base" ]; then started=1; echo "$(date -u +%m-%dT%H:%MZ) started (tpu $base -> $t1 h)"; fi
  else
    if [ "$t1" = "$t0" ]; then flat=$((flat+1)); else flat=0; fi
    if [ $flat -ge 3 ]; then echo "$(date -u +%m-%dT%H:%MZ) tpu use flat at $t1 h, status $s"; break; fi
  fi
  t0=$t1
done
sh tools/fetch_out.sh "$slug" "$dir" '\.log$|summary\.json' | head -3
