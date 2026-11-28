#!/bin/bash
# Mac side: waits for the user's token copy, then sets the pod up and starts run f009. Never reads the token.
cd "$(dirname "$0")/.."
. tools/pod.env
SSH=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=20 -i "$HOME/.ssh/runpod_ed25519" -p "$POD_PORT" "root@$POD_HOST")
DEADLINE=$(( $(date +%s) + ${1:-3000} ))
until "${SSH[@]}" 'test -s /root/.kaggle/access_token' 2>/dev/null; do
  [ $(date +%s) -gt $DEADLINE ] && { echo "NO_TOKEN by deadline"; exit 3; }
  /bin/sleep 20
done
echo "$(date -u +%H:%M) token present"
"${SSH[@]}" 'chmod 600 /root/.kaggle/access_token; cd /root/g4 && ./fetch_min.sh > logs/fetch_min.out 2>&1; tail -3 logs/fetch_min.out; ls logs/*.done | wc -l'
"${SSH[@]}" 'cd /root/g4 && ./venv.sh > logs/venv.out 2>&1; tail -2 logs/venv.out; ./stock/pod_stock_env.sh > logs/stock.out 2>&1; tail -2 logs/stock.out; df -h / | tail -1'
while pgrep -f 'kaggle_gate.py.*--run f009' >/dev/null; do /bin/sleep 10; done
bash tools/pod_gate.sh start f009 && echo "$(date -u +%H:%M) f009 started"
