#!/usr/bin/env python3
"""Builds and pushes the stock-sandbox check (kaggle/stock_check.py) as a CPU Kaggle notebook: what the harness's
own subprocess sandbox grades on the host notebook's image.

    .venv/bin/python tools/stock_gate.py --run s001 --phases diag gold --yes
    .venv/bin/python tools/stock_gate.py --run s002 --phases repair --slug g4-stock-b \
        --repair v1=submissions/main31b_env/skills/env/scripts/repair.py:gold \
        --repair v4=submissions/main31b_env4/skills/env/scripts/repair.py --yes
"""
import argparse
import base64
import gzip
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
from kaggle_gate import DOCKER_IMAGE, KAGGLE, MAX_SOURCE, USER, module_body  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--phases", nargs="+", default=["diag", "gold"], choices=["diag", "gold", "repair"])
    ap.add_argument("--repair", action="append", default=[], metavar="LABEL=SCRIPT[:kind,kind]")
    ap.add_argument("--slug", default="g4-stock")
    ap.add_argument("--repo", default=None, help="only tasks whose id contains this")
    ap.add_argument("--ids", nargs="*", default=None)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()

    tasks = [json.loads(line)["instance_id"] for line in open(ROOT / "data/competition/tasks.jsonl")]
    if a.repo:
        tasks = [t for t in tasks if a.repo in t]
    if a.ids:
        tasks = [t for t in tasks if t in set(a.ids)]
    repairs, kinds = {}, {}
    for spec in a.repair:
        label, rest = spec.split("=", 1)
        path, _, k = rest.partition(":")
        repairs[label] = Path(path).read_text()
        if k:
            kinds[label] = k.split(",")
    if ("repair" in a.phases) != bool(repairs):
        raise SystemExit("the repair phase needs --repair, and --repair needs the repair phase")
    run = {"run": a.run, "mode": "stock", "phases": a.phases, "data_slug": "competitions/gemma-4-developer-agent",
           "task_ids": tasks, "concurrency": a.concurrency, "repair_kinds": kinds, "repairs": sorted(repairs)}
    src = (ROOT / "kaggle" / "stock_check.py").read_text()
    src = src.replace("# @@GOLD_CHECK@@", module_body(ROOT / "kaggle" / "gold_check.py"))
    src = src.replace("__RUN_JSON_B64__", base64.b64encode(json.dumps(run).encode()).decode())
    src = src.replace("__REPAIRS_B64__", base64.b64encode(gzip.compress(json.dumps(repairs).encode())).decode())
    if len(src.encode()) > MAX_SOURCE:
        raise SystemExit(f"kernel source is {len(src.encode())} bytes, over Kaggle's 1 MB cap")
    compile(src, "stock.py", "exec")
    kdir = ROOT / "dist" / a.slug
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "stock.py").write_text(src)
    meta = {"id": f"{USER}/{a.slug}", "title": a.slug, "code_file": "stock.py", "language": "python",
            "kernel_type": "script", "is_private": True, "enable_gpu": False, "enable_tpu": False,
            "enable_internet": False, "docker_image": DOCKER_IMAGE,
            "dataset_sources": ["metric/gemma-4-developer-agent-wheelhouse"],
            "competition_sources": ["gemma-4-developer-agent"], "model_sources": [], "kernel_sources": []}
    (kdir / "kernel-metadata.json").write_text(json.dumps(meta, indent=2))
    print(f"run {a.run}: phases {a.phases}, repairs {sorted(repairs)}, {len(tasks)} tasks, concurrency {a.concurrency}; "
          f"source {len(src.encode())} bytes -> dist/{a.slug}")
    if not a.yes:
        print("dry run; rerun with --yes to push")
        return
    out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
    print((out.stdout + out.stderr).strip())
    (ROOT / "runs" / "kaggle").mkdir(parents=True, exist_ok=True)
    (ROOT / "runs" / "kaggle" / f"{a.run}.json").write_text(json.dumps(run, indent=2))


if __name__ == "__main__":
    main()
