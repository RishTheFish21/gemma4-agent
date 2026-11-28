#!/bin/sh
# Push the packed TPU session (tz2 + 31B memory tests) to rishadsy/g4-tpu-b as soon as Kaggle's single TPU slot is free.
# While rishadsy/g4-tpu (tz1) is queued or running, a push is simply refused; once tz1 has ended, the packed run is pushed
# only if tz1's own-session variant trained (otherwise the same failure would burn another trip through the queue).
cd "$(dirname "$0")/.." || exit 1
push() {
  .venv/bin/python -I tools/kaggle_tpu.py --run tz2 --slug g4-tpu-b --rows-kernel rishadsy/g4-rows-native-ho,rishadsy/g4-lora-data --minutes 240 \
   --variant "n3=+rows_native_comp_ho.jsonl lr=1e-4 alpha=16 epochs=1 save_every=5 val_frac=0.08 val_max=19" \
   --variant "p1=rows_v3_plan_bf.jsonl lr=2e-5 alpha=8 epochs=2 save_every=160 val_frac=0.006 val_max=8 max_minutes=75" \
   --variant "n4=+rows_native_comp_ho.jsonl lr=2e-5 alpha=8 epochs=3 save_every=20 val_frac=0.08 val_max=19" \
   --variant "m1=+rows_v3_plan_bf.jsonl,rows_native_comp_ho.jsonl lr=2e-5 alpha=8 epochs=1 save_every=160 val_frac=0.006 val_max=8 max_minutes=45" \
   --variant "p2=rows_v3_plan_bf.jsonl lr=5e-5 alpha=16 epochs=1 save_every=160 val_frac=0.006 val_max=8 max_minutes=40" \
   --then "run=tz31a model=gemma-4-31b-it-qat-w4a16-ct buckets=6144,8192,10240,14336 mesh=4,2 minutes=90 ram_gb=150 tmp_gb=80 :: a8=rows_v3_plan_bf.jsonl max_len=8192 max_updates=4 save_every=4 epochs=0.05 val_frac=0.006 val_max=2 :: a14=rows_v3_plan_bf.jsonl max_updates=4 save_every=4 epochs=0.05 val_frac=0.006 val_max=2" \
   --then "run=tz31b model=gemma-4-31b-it-qat-w4a16-ct buckets=6144,8192,10240,14336 mesh=2,4 minutes=75 ram_gb=150 tmp_gb=80 :: b8=rows_v3_plan_bf.jsonl max_len=8192 max_updates=4 save_every=4 epochs=0.05 val_frac=0.006 val_max=2 :: b14=rows_v3_plan_bf.jsonl max_updates=4 save_every=4 epochs=0.05 val_frac=0.006 val_max=2" \
   "$@" < /dev/null 2>&1 | tail -1 | cut -c1-200
}
i=0
while [ $i -lt 500 ]; do
  st=$(.venv/bin/kaggle kernels status rishadsy/g4-tpu 2>&1 | tail -1)
  case "$st" in
    *COMPLETE*|*ERROR*|*CANCEL*)
      rm -rf runs/kaggle_lora/tz1_check; mkdir -p runs/kaggle_lora/tz1_check
      .venv/bin/kaggle kernels output rishadsy/g4-tpu -p runs/kaggle_lora/tz1_check --file-pattern 'summary\.json$' >/dev/null 2>&1
      ok=$(.venv/bin/python -I -c "
import json, glob
f = glob.glob('runs/kaggle_lora/tz1_check/**/summary.json', recursive=True)
s = json.load(open(f[0])) if f else {}
print('yes' if s.get('stages', {}).get('variant_n3', {}).get('ok') else 'no')" < /dev/null 2>/dev/null)
      if [ "$ok" != yes ]; then echo "$(date -u +%H:%MZ) tz1 ended ($st) without a trained n3: packed run NOT pushed"; exit 2; fi
      echo "$(date -u +%H:%MZ) tz1 ended with n3 trained";;
  esac
  out=$(push --yes)
  case "$out" in *"successfully pushed"*) echo "$(date -u +%H:%MZ) packed run pushed (tz1 was: $st): $out"; exit 0;; esac
  i=$((i+1)); sleep 300
done
echo "gave up after $i tries: $out"; exit 1
