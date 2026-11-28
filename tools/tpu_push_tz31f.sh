#!/bin/sh
# Third 31B session (-> rishadsy/g4-tpu-d). g4-tpu-c (tz31c/tz31d) ran out of HBM in the train step on every bucket at
# mesh 2,4 with 420 modules: 21-22 GB of temporaries whatever the length (weights are 7.35 GB a chip, so 8.4 GB is free),
# which fits "the fsdp all-gather of every layer's weights is kept from the forward to the backward pass" (58.8 GB / 4).
# This session hedges two ways: job tz31f uses mesh 1,8 (no fsdp axis, so no gather; one row per update); job tz31g
# keeps mesh 2,4 but adapts only the top 20 layers' attention (backward pass covers a third of the layers). Both use the
# low-dose 80-module variants planned for tz31e; f1 (top 10 layers) runs last on whatever time the job has left (most of it if the others failed fast).
# Push ONCE (one batch TPU session at a time; never re-push while queued). Needs about 8.5 TPU-h.
cd "$(dirname "$0")/.." || exit 1
MOD='layers/(4[0-9]|5[0-9])/attn/(q_einsum|kv_einsum|attn_vec_einsum).*'
MOD10='layers/5[0-9]/attn/(q_einsum|kv_einsum|attn_vec_einsum).*'
C="lr=3e-5 alpha=32 rank=32 epochs=1 val_max=4 modules=$MOD"
A="save_every=20 max_minutes=50"
B="save_every=10 max_minutes=42"
.venv/bin/python -I tools/kaggle_tpu.py --run tz31f --slug g4-tpu-d --rows-kernel rishadsy/g4-rows-native,rishadsy/g4-lora-data \
  --model gemma-4-31b-it-qat-w4a16-ct --buckets 4096,6144,8192,10240,14336 --mesh 1,8 --minutes 270 \
  --variant "u1=+rows_native_comp.jsonl tier=native_31b val_frac=0.04 $C $A" \
  --variant "u2=rows_v3_plan_bf.jsonl max_len=8192 phase=edit max_updates=240 val_frac=0.006 $C $A" \
  --variant "u3=rows_v3_plan_bf.jsonl max_len=8192 think=mask max_updates=240 val_frac=0.006 $C $A" \
  --variant "t1=rows_v3_plan_bf.jsonl max_len=10240 max_updates=240 val_frac=0.006 $C $A" \
  --variant "f1=rows_v3_plan_bf.jsonl max_len=8192 max_updates=400 val_frac=0.006 lr=3e-5 alpha=32 rank=32 epochs=1 val_max=4 modules=$MOD10 save_every=20 max_minutes=150" \
  --then "run=tz31g mesh=2,4 minutes=190 ram_gb=150 tmp_gb=80 :: u1=+rows_native_comp.jsonl tier=native_31b val_frac=0.04 $C $B :: u2=rows_v3_plan_bf.jsonl max_len=8192 phase=edit max_updates=120 val_frac=0.006 $C $B :: u3=rows_v3_plan_bf.jsonl max_len=8192 think=mask max_updates=120 val_frac=0.006 $C $B :: t1=rows_v3_plan_bf.jsonl max_len=10240 max_updates=120 val_frac=0.006 $C $B :: f1=rows_v3_plan_bf.jsonl max_len=8192 max_updates=200 val_frac=0.006 lr=3e-5 alpha=32 rank=32 epochs=1 val_max=4 modules=$MOD10 save_every=10 max_minutes=100" \
  "$@" < /dev/null 2>&1 | tail -4
