#!/bin/bash
# LoRA training on the rented GPU (the trainer is tools/lora/train_lora.py; see its docstring for options).
#   tools/pod_lora.sh push                      copy the trainer, the environment script and the built training rows
#                                               (data/lora/*.jsonl, *.json -> /root/g4/lora/data/) to the pod
#   tools/pod_lora.sh venv                      build the training environment on the pod (once per pod)
#   tools/pod_lora.sh start <run> <model> [trainer options]   start training in a detached tmux session
#                                               <model> = e4b or 31b; output in /root/g4/lora/<run>/
#   tools/pod_lora.sh tail <run> [n]            last lines of its log
#   tools/pod_lora.sh fetch <run> <ckpt>        copy one exported checkpoint to adapters_local/<run>/<ckpt>/
set -e
cd "$(dirname "$0")/.."
. tools/pod.env
KEY="$HOME/.ssh/runpod_ed25519"
SSH=(ssh -o BatchMode=yes -o IdentitiesOnly=yes -i "$KEY" -p "$POD_PORT" "root@$POD_HOST")
KIT=/kaggle/input/datasets/dmitriigluzdov/gemma-4-serving-and-lora-verification-kit
cmd=$1; run=$2
case "$cmd" in
  push)
    "${SSH[@]}" "mkdir -p /root/g4/lora"
    scp -q -o IdentitiesOnly=yes -i "$KEY" -P "$POD_PORT" tools/lora/train_lora.py tools/pod_bootstrap/lora_venv.sh "root@$POD_HOST:/root/g4/lora/"
    rsync -az -e "ssh -o IdentitiesOnly=yes -i $KEY -p $POD_PORT" --include '*.jsonl' --include '*.json' --exclude 'trees/' --exclude '*/' data/lora/ "root@$POD_HOST:/root/g4/lora/data/"
    "${SSH[@]}" "chmod +x /root/g4/lora/lora_venv.sh; ls -la /root/g4/lora /root/g4/lora/data | cut -c1-120" ;;
  venv)
    "${SSH[@]}" "tmux new-session -d -s tvenv '/root/g4/lora/lora_venv.sh > /root/g4/logs/tvenv.log 2>&1' && echo started; sleep 2; tail -3 /root/g4/logs/tvenv.log" ;;
  start)
    model=$3; shift 3
    case "$model" in
      e4b) M=/kaggle/input/models/google/gemma-4/Other/gemma-4-e4b-it-qat-w4a16-ct/2; N=google/gemma-4-E4B-it-qat-w4a16-ct ;;
      31b) M=/kaggle/input/models/google/gemma-4/Other/gemma-4-31b-it-qat-w4a16-ct/2; N=google/gemma-4-31b-it-qat-w4a16-ct ;;
      *) echo "model must be e4b or 31b"; exit 2 ;;
    esac
    "${SSH[@]}" "mkdir -p /root/g4/lora/$run && tmux new-session -d -s lora-$run 'cd /root/g4/lora && M=\$(dirname \$(find $M -name config.json | head -1)) && /root/g4/tvenv/bin/python train_lora.py --model \$M --kit $KIT --out /root/g4/lora/$run --served-name $N $* > /root/g4/lora/$run/train.log 2>&1' && echo started lora-$run" ;;
  tail)
    "${SSH[@]}" "tail -${3:-12} /root/g4/lora/$run/train.log | cut -c1-400; tmux has-session -t lora-$run 2>/dev/null && echo '(running)' || echo '(not running)'" ;;
  fetch)
    ck=$3; mkdir -p "adapters_local/$run/$ck"
    rsync -az -e "ssh -o IdentitiesOnly=yes -i $KEY -p $POD_PORT" "root@$POD_HOST:/root/g4/lora/$run/$ck/" "adapters_local/$run/$ck/" && ls -la "adapters_local/$run/$ck" | awk '{print $5, $9}'
    rsync -az -e "ssh -o IdentitiesOnly=yes -i $KEY -p $POD_PORT" "root@$POD_HOST:/root/g4/lora/$run/log.jsonl" "adapters_local/$run/log.jsonl" ;;
  *) echo "usage: tools/pod_lora.sh push|venv|start|tail|fetch ..."; exit 2 ;;
esac
