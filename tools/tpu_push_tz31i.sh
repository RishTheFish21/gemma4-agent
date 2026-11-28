#!/bin/sh
# Fifth 31B session (-> rishadsy/g4-tpu-f): tz31h still ran out of HBM (17.4 GB at 8192, ~13.5 GB fixed); the step now donates model+optimizer like the public trainer. Earlier note: tz31g ran out of HBM on every train step whatever the modules or length.
# A public 31B TPU trainer (verracodeguacas, "Short-Thought Trainer": all seven module kinds, 60 layers, buckets to
# 20,480 on the same machine) differs from ours in: per-layer remat (RematConfig.DECODER; ours used BLOCK, which only
# wraps the MLP), splash block 512, logits only at target positions, fp32 master LoRA weights. kaggle/tpu_runner.py now
# does all four by default. One job, mesh 2,4. Push ONCE; never re-push while queued. Needs up to 8 TPU-h (9.06 left).
cd "$(dirname "$0")/.." || exit 1
MOD='layers/(4[0-9]|5[0-9])/attn/(q_einsum|kv_einsum|attn_vec_einsum).*'
C="lr=3e-5 alpha=32 rank=32 epochs=1 val_max=4 modules=$MOD save_every=20 max_minutes=80"
.venv/bin/python -I tools/kaggle_tpu.py --run tz31i --slug g4-tpu-f --rows-kernel rishadsy/g4-rows-native,rishadsy/g4-lora-data \
  --model gemma-4-31b-it-qat-w4a16-ct --buckets 4096,6144,8192,10240,14336 --mesh 2,4 --minutes 400 \
  --variant "u1=+rows_native_comp.jsonl tier=native_31b val_frac=0.04 $C" \
  --variant "t1=rows_v3_plan_bf.jsonl max_len=10240 max_updates=240 val_frac=0.006 $C" \
  --variant "u2=rows_v3_plan_bf.jsonl max_len=8192 phase=edit max_updates=240 val_frac=0.006 $C" \
  --variant "u3=rows_v3_plan_bf.jsonl max_len=8192 think=mask max_updates=240 val_frac=0.006 $C" \
  "$@" < /dev/null 2>&1 | tail -4
