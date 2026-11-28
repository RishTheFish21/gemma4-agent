#!/bin/bash
# Runs a gate script built by `tools/kaggle_gate.py ... --pod` on the rented GPU, and fetches its results.
#   tools/pod_gate.sh start p001     copy dist/pod/p001.py to the pod and start it in a detached tmux session
#   tools/pod_gate.sh tail p001      last lines of its log
#   tools/pod_gate.sh fetch p001     copy results to runs/pod/p001/ (traces included)
# The pod's address changes with every deployment: set it in tools/pod.env (POD_HOST, POD_PORT).
set -e
cd "$(dirname "$0")/.."
. tools/pod.env
SSH=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -i "$HOME/.ssh/runpod_ed25519" -p "$POD_PORT" "root@$POD_HOST")
cmd=$1; run=$2
case "$cmd" in
  start)
    scp -q -o IdentitiesOnly=yes -i "$HOME/.ssh/runpod_ed25519" -P "$POD_PORT" "dist/pod/$run.py" "root@$POD_HOST:/root/g4/runs-$run.py"
    "${SSH[@]}" "mkdir -p /kaggle/working/$run && tmux new-session -d -s $run 'cd /root/g4 && G4_WORK=/kaggle/working/$run G4_SKIP_WHEELHOUSE=1 G4_STOCK_PY=\$(cat /root/g4/stock/python_path.txt 2>/dev/null) /root/g4/venv/bin/python /root/g4/runs-$run.py > /kaggle/working/$run/gate.log 2>&1' && echo started $run" ;;
  after)  # tools/pod_gate.sh after p001 p002: start p002 when p001's session has ended (one model server at a time)
    prev=$2; run=$3
    scp -q -o IdentitiesOnly=yes -i "$HOME/.ssh/runpod_ed25519" -P "$POD_PORT" "dist/pod/$run.py" "root@$POD_HOST:/root/g4/runs-$run.py"
    "${SSH[@]}" "mkdir -p /kaggle/working/$run && tmux new-session -d -s $run 'while tmux has-session -t $prev 2>/dev/null; do sleep 20; done; cd /root/g4 && G4_WORK=/kaggle/working/$run G4_SKIP_WHEELHOUSE=1 G4_STOCK_PY=\$(cat /root/g4/stock/python_path.txt 2>/dev/null) /root/g4/venv/bin/python /root/g4/runs-$run.py > /kaggle/working/$run/gate.log 2>&1' && echo queued $run after $prev" ;;
  probe)  # tools/pod_gate.sh probe: copy the first-edit probe rows (tools/lora/build_edit_probe.py) for --recall-kinds T
    scp -q -o IdentitiesOnly=yes -i "$HOME/.ssh/runpod_ed25519" -P "$POD_PORT" data/lora/edit_probe.json "root@$POD_HOST:/root/g4/edit_probe.json" && echo copied ;;
  tail)
    "${SSH[@]}" "tail -${3:-15} /kaggle/working/$run/gate.log | cut -c1-240; tmux has-session -t $run 2>/dev/null && echo '(running)' || echo '(not running)'" ;;
  fetch)
    mkdir -p "runs/pod/$run"
    rsync -az -e "ssh -o IdentitiesOnly=yes -i $HOME/.ssh/runpod_ed25519 -p $POD_PORT" --exclude attempts --exclude candidates \
      "root@$POD_HOST:/kaggle/working/$run/" "runs/pod/$run/" && ls "runs/pod/$run" ;;
  *) echo "usage: tools/pod_gate.sh start|tail|fetch <run>"; exit 2 ;;
esac
