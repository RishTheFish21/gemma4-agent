#!/bin/bash
# Mac side: returns when the pod run's tmux session has ended, or at the deadline (epoch seconds), or after N s for an early look.
cd "$(dirname "$0")/.."; . tools/pod.env
run=$1; deadline=$2
SSH=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=20 -i "$HOME/.ssh/runpod_ed25519" -p "$POD_PORT" "root@$POD_HOST")
while [ $(date +%s) -lt $deadline ]; do
  "${SSH[@]}" "tmux has-session -t $run" 2>/dev/null; rc=$?
  [ $rc -eq 1 ] && { echo "ENDED $(date -u +%H:%M)"; break; }
  /bin/sleep 60
done
[ $(date +%s) -ge $deadline ] && echo "DEADLINE $(date -u +%H:%M)"
bash tools/pod_gate.sh tail $run 12
