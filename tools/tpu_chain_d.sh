#!/bin/sh
# Kaggle allows one batch TPU session; g4-tpu-c (tz31c/tz31d) holds it while queued. Retry the push of the small-adapter
# 31B run (tz31e -> rishadsy/g4-tpu-d) every 10 minutes until it is accepted ONCE, then stop. Never pushes twice.
cd "$(dirname "$0")/.." || exit 1
i=0
while [ $i -lt 600 ]; do
  out=$(.venv/bin/python -I tools/kaggle_tpu.py --run tz31e --slug g4-tpu-d --rows-kernel rishadsy/g4-lora-data \
    --model gemma-4-31b-it-qat-w4a16-ct --buckets 6144,8192 --mesh 2,4 --minutes 170 \
    --variant "r1=rows_v3_plan_bf.jsonl max_len=8192 lr=5e-5 alpha=32 rank=32 epochs=1 save_every=100 val_frac=0.006 val_max=4 max_minutes=140 modules=layers/(4[0-9]|5[0-9])/attn/(q_einsum|kv_einsum|attn_vec_einsum).*" \
    --yes < /dev/null 2>&1 | tail -1)
  case "$out" in *"successfully pushed"*) echo "$(date -u +%m-%dT%H:%MZ) pushed after $i refusals: $out"; exit 0;; esac
  i=$((i+1)); sleep 600
done
echo "$(date -u +%m-%dT%H:%MZ) gave up: $out"
