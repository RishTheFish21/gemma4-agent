#!/bin/sh
# Sixth 31B session (-> rishadsy/g4-tpu-g). tz31i trained all four variants once donation was on (~5,500 tok/s, all
# lengths to 14336 fit). This one spends the rest of the week's TPU quota (5.57 h) on longer doses: full epochs and a
# lower-lr arm. Post-train validation still runs out of HBM (not fixed here: checkpoints are picked on GPU tests).
# Push ONCE; never re-push while queued.
cd "$(dirname "$0")/.." || exit 1
MOD='layers/(4[0-9]|5[0-9])/attn/(q_einsum|kv_einsum|attn_vec_einsum).*'
C="alpha=32 rank=32 val_max=4 modules=$MOD max_minutes=70"
.venv/bin/python -I tools/kaggle_tpu.py --run tz31j --slug g4-tpu-g --rows-kernel rishadsy/g4-rows-native,rishadsy/g4-lora-data \
  --model gemma-4-31b-it-qat-w4a16-ct --buckets 4096,6144,8192,10240,14336 --mesh 2,4 --minutes 280 \
  --variant "u5=+rows_native_comp.jsonl tier=native_31b val_frac=0.04 lr=3e-5 epochs=3 save_every=40 $C" \
  --variant "t2=rows_v3_plan_bf.jsonl max_len=10240 val_frac=0.006 lr=3e-5 epochs=1 save_every=80 $C" \
  --variant "u4=rows_v3_plan_bf.jsonl max_len=8192 think=mask val_frac=0.006 lr=1e-5 epochs=1 save_every=80 $C" \
  --variant "u6=rows_v3_plan_bf.jsonl max_len=8192 phase=edit val_frac=0.006 lr=3e-5 epochs=1 save_every=80 $C" \
  "$@" < /dev/null 2>&1 | tail -3
