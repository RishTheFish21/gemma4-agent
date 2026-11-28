# Pod bootstrap (RunPod, no volume: everything is lost on stop)

1. Set `POD_HOST` / `POD_PORT` in `tools/pod.env` (RunPod: Connect, "SSH over exposed TCP").
2. From the Mac: `tools/pod_bootstrap/push.sh` (base tools, uv, the Kaggle CLI in its own venv, these scripts,
   `/workspace` moved aside because the harness and `sandbox/setup.py` test for that literal path).
3. The user copies the Kaggle token themself (never done by the assistant):
   `scp -i ~/.ssh/runpod_ed25519 -P $POD_PORT ~/.kaggle/access_token root@$POD_HOST:/root/.kaggle/access_token`
4. On the pod, in tmux: `/root/g4/fetch.sh` (about 20 min), then `/root/g4/venv.sh`, then `/root/g4/stock/pod_stock_env.sh`.

## LoRA training (added Nov 12)

After steps 1-4 (`fetch.sh` now also downloads the trajectory kit, 7 GB):
5. From the Mac: `tools/pod_lora.sh push`, then `tools/pod_lora.sh venv` (separate environment in `/root/g4/tvenv`;
   the serving environment is not touched). Check `/root/g4/logs/tvenv.log` ends with `TVENV_OK`.
6. Gate first, at full length (loads the base, checks its loss, two updates on the longest row, export and reload;
   shows peak memory and seconds per 32k-token update):
   `tools/pod_lora.sh start g1 e4b --mode gate --whole data/whole_off_h6.jsonl --exclude-repos data/exclude_eval_repos.json --max-context 32768 --precompact 14336`,
   then `tools/pod_lora.sh tail g1`. (The same gate passed on the Mac at 3,000 tokens on Nov 13.)
7. Train: `tools/pod_lora.sh start w1 e4b --whole data/whole_off_h6.jsonl --exclude-repos data/exclude_eval_repos.json --max-context 32768 --precompact 14336 --accum 4`
   (1,550 teacher trajectories cut where the scorer would compact the history: 25.7k actions, 23.7M tokens, 388 updates per epoch; `whole_off_h6` = six tools, no code-graph section, matching `--teacher`). Checkpoints are exported every 100 updates to
   `/root/g4/lora/w1/ckpt-NNNNN/`; copy one back with `tools/pod_lora.sh fetch w1 ckpt-00100`.
8. Bundle and test: `.venv/bin/python -I tools/build_lora.py e4b_lw1 e4b_bf adapters_local/w1/ckpt-00388 --teacher`
   (control without an adapter: `submissions/e4b_t0`), then the usual `tools/kaggle_gate.py submissions/e4b_lw1
   submissions/e4b_t0 ... --pod` and `tools/pod_gate.sh start <run>`. The pod runner mounts every candidate's adapter
   on one server; adapter names are the bundle names.

The training rows are built on the Mac (`tools/lora/build_whole.py`, needs the kit, the E4B tokenizer/template and
the fetched file listings) and copied by `pod_lora.sh push`; the kit on the pod is only needed for per-step tiers.

A network volume, if the pod has one, must not be mounted at `/workspace` (the harness needs that literal path).
