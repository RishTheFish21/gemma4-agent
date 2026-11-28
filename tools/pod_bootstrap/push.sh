#!/bin/bash
# Runs on the Mac: first contact with a fresh pod.
set -e
cd "$(dirname "$0")/../.."
. tools/pod.env
KEY="$HOME/.ssh/runpod_ed25519"
SSH=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -i "$KEY" -p "$POD_PORT" "root@$POD_HOST")
"${SSH[@]}" 'mkdir -p /root/g4/logs /root/g4/stock /root/.kaggle /kaggle/input /kaggle/working && chmod 700 /root/.kaggle
  (command -v tmux >/dev/null && command -v rsync >/dev/null && command -v unzip >/dev/null) || (apt-get update -qq && apt-get install -y -qq tmux rsync unzip git >/dev/null)
  command -v uv >/dev/null || (curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1; ln -sf /root/.local/bin/uv /usr/local/bin/uv)
  [ -x /root/g4/kcli/bin/kaggle ] || (uv venv -q --python 3.12 /root/g4/kcli && uv pip install -q --python /root/g4/kcli/bin/python kaggle six)
  if [ -d /workspace ] && ! mountpoint -q /workspace; then mv /workspace /workspace_runpod_off; fi
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; df -h / | tail -1; nproc; free -g | sed -n 2p'
scp -q -o IdentitiesOnly=yes -i "$KEY" -P "$POD_PORT" tools/pod_bootstrap/fetch.sh tools/pod_bootstrap/venv.sh "root@$POD_HOST:/root/g4/"
scp -q -o IdentitiesOnly=yes -i "$KEY" -P "$POD_PORT" tools/pod_stock_env.sh runs/kaggle/s001/stock/host_freeze.txt "root@$POD_HOST:/root/g4/stock/"
"${SSH[@]}" 'chmod +x /root/g4/*.sh /root/g4/stock/*.sh; ls /root/g4 /root/g4/stock'
