#!/bin/sh
# Kaggle drops a TPU session that has waited about 9 hours in the queue without saying so (its status stays QUEUED):
# seen twice on Nov 18-19. While rishadsy/g4-tpu-b is QUEUED, try the push again every 10 minutes: Kaggle refuses it while
# the queued session is alive ("Maximum batch TPU session count of 1 reached") and accepts it once that session is gone,
# which puts the run back in the queue. Stops when the run starts or ends.
cd "$(dirname "$0")/.." || exit 1
i=0
while [ $i -lt 1000 ]; do
  st=$(.venv/bin/kaggle kernels status rishadsy/g4-tpu-b 2>&1 | tail -1)
  case "$st" in
    *RUNNING*|*COMPLETE*|*ERROR*|*CANCEL*) echo "$(date -u +%m-%dT%H:%MZ) $st"; exit 0;;
    *QUEUED*)
      out=$(sh tools/tpu_push_tz2.sh --yes)
      case "$out" in *"successfully pushed"*) echo "$(date -u +%m-%dT%H:%MZ) queued session was gone; pushed again: $out";; esac;;
  esac
  i=$((i+1)); sleep 600
done
