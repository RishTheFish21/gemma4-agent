#!/bin/sh
# Second 31B session (tz31e -> rishadsy/g4-tpu-d): three low-dose, reasoning-preserving variants on 80 modules.
# Push ONCE, after g4-tpu-c has finished (one batch TPU session at a time; every accepted push runs).
# Before pushing: read g4-tpu-c's log for memory at mesh 2,4 / 14,336 tokens and tok/s, and check the TPU hours left
# (this session can take up to 195 min). Extra arguments are passed through (--yes to push; without it a dry run).
cd "$(dirname "$0")/.." || exit 1
MOD='layers/(4[0-9]|5[0-9])/attn/(q_einsum|kv_einsum|attn_vec_einsum).*'
COMMON="lr=3e-5 alpha=32 rank=32 epochs=1 save_every=10 val_max=4 max_minutes=40 modules=$MOD"
.venv/bin/python -I tools/kaggle_tpu.py --run tz31e --slug g4-tpu-d --rows-kernel rishadsy/g4-rows-native,rishadsy/g4-lora-data \
  --model gemma-4-31b-it-qat-w4a16-ct --buckets 6144,8192,10240,14336 --mesh 2,4 --minutes 170 \
  --variant "u1=+rows_native_comp.jsonl tier=native_31b val_frac=0.04 $COMMON" \
  --variant "u2=rows_v3_plan_bf.jsonl max_len=8192 phase=edit max_updates=120 val_frac=0.006 $COMMON" \
  --variant "u3=rows_v3_plan_bf.jsonl max_len=8192 think=mask max_updates=120 val_frac=0.006 $COMMON" "$@" < /dev/null 2>&1 | tail -3
