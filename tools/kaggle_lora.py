"""Build and push the Kaggle LoRA training notebook (rishadsy/g4-lora): the free-GPU replacement for the pod.

    .venv/bin/python -I tools/kaggle_lora.py --run tg1 --gate            # dry run of a gate (memory, speed, export)
    .venv/bin/python -I tools/kaggle_lora.py --run tg1 --gate --yes      # push
    .venv/bin/python -I tools/kaggle_lora.py --run tw1 --yes -- --epochs 0.6 --accum 4 --max-hours 5.0 --save-every 25
Everything after `--` goes to tools/lora/train_lora.py. Fetch results with
    .venv/bin/kaggle kernels output rishadsy/g4-lora -p runs/kaggle_lora/<run>
The notebook installs its own environment from PyPI (internet on; no competition data attached), rebuilds the
training rows from the public kit with tools/lora/build_whole.py, and trains E4B over the four L4s: by default two
processes of two cards each that share every update. L4x4 sessions use GPU quota at twice the normal rate.
"""
from __future__ import annotations

import argparse
import base64
import io
import re
import json
import lzma
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KAGGLE = str(ROOT / ".venv" / "bin" / "kaggle")
USER = "rishadsy"
KIT = "dmitriigluzdov/gemma-4-serving-and-lora-verification-kit"
PINS = ["accelerate==1.15.0", "compressed-tensors==0.20.1", "jinja2==3.1.6", "peft==0.21.2", "safetensors==0.8.0",
        "torch==2.15.0", "transformers==5.22.2"]  # tools/pod_bootstrap/lora_venv.sh
BUILD = ["--graph", "no_graph", "--drop-tools", "get_code_neighbors,search_similar_code,get_code_subgraph",
         "--finish", "The fix is implemented and the patch is submitted."]  # = data/lora/whole_off_h6.jsonl
MAX_SOURCE = 1_000_000
# the image the gate notebooks pin (Python 3.12); with the competition attached it gets the L4x4 machine
DOCKER_IMAGE = "gcr.io/kaggle-private-byod/python@sha256:37c64f7dd9c54116ecd1bcc88817c5469b88387388fade02bfa8bf3fc647d461"
ENV_KERNEL = f"{USER}/g4-lora-env"
DATA_KERNEL = f"{USER}/g4-lora-data"
SRC_REV = "35455389ab51bf5e2306bfd436ef72d0f98bf882"  # the revision of the trajectories the kit converted (CC BY 4.0)
TASK_REV = "main"
TOK_PINS = ["transformers==5.22.2", "jinja2==3.1.6"]
CONVERT = ["--per-issue", "1", "--spare", "2"]
PRUNE = ["--prune", "flow", "--fit", "13800", "--sandbox-paths"]  # = data/lora/whole_v3_flow.jsonl
WHEELHOUSE = "metric/gemma-4-developer-agent-wheelhouse"  # the harness wheels: its edit matcher is read from them
DATA_SRC = '''# CPU notebook, internet on: builds the adapter training rows (tools/kaggle_lora.py --data).
#   rows_v3_flow.jsonl     trimmed rows from the source runs, one per issue (convert_source.py + build_whole.py --records)
#   rows_v3_flow_ep.jsonl  the same rows with only the calls from the first edit on as targets (--loss edit-phase)
#   rows_v3_plan.jsonl     thinking on: each step opens with a short thought, an edit's thought states the change (old lines, new lines)
import base64, glob, hashlib, json, lzma, os, subprocess, sys, time, urllib.request
from pathlib import Path
T0 = time.time()
W = Path("/kaggle/working"); B = Path("/tmp/build"); B.mkdir(exist_ok=True)
def log(*a): print(f"[{(time.time() - T0) / 60:5.1f}m]", *a, flush=True)
for name, text in json.loads(base64.b64decode("__FILES__")).items():
    (B / name).write_text(text)
(B / "trees.json").write_bytes(lzma.decompress(base64.b85decode("__TREES__")))
kit = Path(sorted(glob.glob("/kaggle/input/**/lora_external_A.jsonl", recursive=True))[0]).parent
model = Path([p for p in sorted(glob.glob("/kaggle/input/**/tokenizer_config.json", recursive=True)) if "__MODEL__" in p][0]).parent
HF = "https://huggingface.co/datasets/nebius"
urllib.request.urlretrieve(HF + "/SWE-rebench-openhands-trajectories/resolve/__REV__/trajectories.parquet", "/tmp/trajectories.parquet")
os.makedirs("/tmp/tasks", exist_ok=True)
for n in ("test-00000-of-00002.parquet", "test-00001-of-00002.parquet"):
    urllib.request.urlretrieve(HF + "/SWE-rebench/resolve/__TASKREV__/data/" + n, "/tmp/tasks/" + n)
log("source", os.path.getsize("/tmp/trajectories.parquet"), "bytes; kit", kit, "; tokenizer", model)
def run(*cmd, env=None):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, env=env)
    log(Path(str(cmd[1])).name, "exit", r.returncode); print((r.stdout + r.stderr)[-3500:], flush=True)
    assert r.returncode == 0
r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", "/tmp/tp", *__PINS__], capture_output=True, text=True)
log("pip exit", r.returncode, (r.stdout + r.stderr)[-600:]); assert r.returncode == 0
ENV = dict(os.environ, PYTHONPATH="/tmp/tp")
wheels = Path(sorted(glob.glob("/kaggle/input/**/swegemma-*.whl", recursive=True))[0]).parent
run(sys.executable, B / "convert_source.py", "--wheelhouse", wheels, "--src", "/tmp/trajectories.parquet", "--tasks", "/tmp/tasks", "--kit", kit, "--cache", "/tmp/filecache",
    "--out", "/tmp/records.jsonl", "--exclude-repos", B / "exclude_eval_repos.json", *__CONVERT__)
common = ["--tok", model, "--kit", kit, *__BUILD__, "--tail", B / "prompt_tail.json", "--tree-text", B / "trees.json", *__PRUNE__]
run(sys.executable, B / "build_whole.py", *common, "--out", W / "rows_v3_flow.jsonl", "--tiers", "", "--records", "/tmp/records.jsonl", env=ENV)
run(sys.executable, B / "build_whole.py", *common, "--loss", "edit-phase", "--out", W / "rows_v3_flow_ep.jsonl", "--tiers", "", "--records", "/tmp/records.jsonl", env=ENV)
run(sys.executable, B / "build_whole.py", *common, "--fit", "12600", "--think", "--think-style", "plan", "--thought-cap", "1700", "--thought-filler", "Done.",
    "--out", W / "rows_v3_plan.jsonl", "--tiers", "", "--records", "/tmp/records.jsonl", env=ENV)
# the same with the header of the bundle the adapter is served with (e4b_bf: its system prompt, nine tools, 28 calls)
run(sys.executable, B / "build_whole.py", "--tok", model, "--kit", kit, "--graph", "with_graph", "--system-file", B / "system_bf.md", "--calls", "28",
    "--finish", __FINISH__, "--tail", B / "prompt_tail.json", "--tree-text", B / "trees.json", "--prune", "flow", "--sandbox-paths", "--fit", "12600",
    "--think", "--think-style", "plan", "--thought-cap", "1700", "--thought-filler", "Done.",
    "--out", W / "rows_v3_plan_bf.jsonl", "--tiers", "", "--records", "/tmp/records.jsonl", env=ENV)
for f in ("rows_v3_flow.jsonl", "rows_v3_flow_ep.jsonl", "rows_v3_plan.jsonl", "rows_v3_plan_bf.jsonl"):
    h = hashlib.sha256()
    with open(W / f, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            h.update(chunk)
    log(f, os.path.getsize(W / f), "bytes sha256", h.hexdigest()[:16], "lines", sum(1 for _ in open(W / f)))
'''
ENV_SRC = '''# CPU notebook, internet on: downloads the LoRA training environment's wheels for the offline L4x4 notebook.
import os, subprocess, sys
PINS = %s
print("python", sys.version.split()[0])
dest = "/kaggle/working/wheels"
# no platform flags: this notebook runs the same image as the GPU notebook, so pip's own resolution is the right one
r = subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--dest", dest, "--prefer-binary", *PINS],
                   capture_output=True, text=True)
print("pip download exit", r.returncode, (r.stdout + r.stderr)[-3000:])
names = sorted(os.listdir(dest)) if os.path.isdir(dest) else []
print(len(names), "wheels,", round(sum(os.path.getsize(os.path.join(dest, n)) for n in names) / 2**30, 2), "GiB")
print(" ".join(n.split("-")[0] + "-" + n.split("-")[1] for n in names))
assert r.returncode == 0 and any(n.startswith("torch-") for n in names)
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="env")
    ap.add_argument("--env", action="store_true", help="push the CPU notebook that downloads the training wheels (once)")
    ap.add_argument("--gate", action="store_true", help="two updates on the longest row, export and reload; tries 2x2 then 1x4")
    ap.add_argument("--model", default="gemma-4-e4b-it-qat-w4a16-ct")
    ap.add_argument("--shard", type=int, default=2)
    ap.add_argument("--world", type=int, default=2)
    ap.add_argument("--slug", default="g4-lora", help="kernel to push; a continuation needs its own slug, because pushing "
                    "g4-lora again replaces the output it would read")
    ap.add_argument("--init-kernel", help="USER/SLUG of the training notebook whose output holds the checkpoint to continue from")
    ap.add_argument("--init-ckpt", help="path suffix of that checkpoint directory, e.g. tw1/train/out/ckpt-00239")
    ap.add_argument("--data", action="store_true", help="push the CPU notebook that rebuilds thoughts.jsonl (once)")
    ap.add_argument("--thoughts", action="store_true", help="train on rows that carry the teacher's text as thoughts "
                    "(thinking on); needs the output of --data")
    ap.add_argument("--rows", help="train on a rows file the data notebook already built (rows_src_p1.jsonl, "
                    "rows_kit_p2.jsonl); a comma list concatenates them (an issue in both is taken from the first)")
    ap.add_argument("--prune", choices=["min", "ctx", "ctx+test"], help="train on trimmed trajectories (build_whole.py "
                    "--prune); needs the output of --data")
    ap.add_argument("--variant", action="append", default=[], metavar='"TAG=ROWS[,ROWS2] [trainer options]"',
                    help="one training run of several in the same session, each with its own rows and options (they "
                         "come after the common ones, so they win), e.g. --variant \"n1=rows_native.jsonl --lr 2e-5 --alpha 8\"; "
                         "a `+` before ROWS keeps every row (several sessions of one task) instead of one per issue")
    ap.add_argument("--rows-kernel", default="", help="comma list of further notebooks (USER/SLUG) whose output holds rows "
                    "files, e.g. rishadsy/g4-rows-native from tools/kaggle_rows.py")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("trainer", nargs="*", help="after --: options for train_lora.py")
    args = ap.parse_args()

    if args.env:
        kdir = ROOT / "dist" / "g4-lora-env"
        kdir.mkdir(parents=True, exist_ok=True)
        (kdir / "env.py").write_text(ENV_SRC % json.dumps(PINS))
        (kdir / "kernel-metadata.json").write_text(json.dumps({
            "id": ENV_KERNEL, "title": "g4-lora-env", "code_file": "env.py", "language": "python", "kernel_type": "script",
            "is_private": True, "enable_gpu": False, "enable_tpu": False, "enable_internet": True, "docker_image": DOCKER_IMAGE,
            "dataset_sources": [], "competition_sources": [], "kernel_sources": [], "model_sources": []}, indent=2))
        if not args.yes:
            print(f"dry run: kernel written to {kdir}; rerun with --yes to push")
            return
        out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
        print((out.stdout + out.stderr).strip())
        return
    if args.data:
        import sys
        sys.path.insert(0, str(ROOT / "tools" / "lora"))
        from harness_tree import tree as harness_tree
        kdir = ROOT / "dist" / "g4-lora-data"
        kdir.mkdir(parents=True, exist_ok=True)
        files = {n: (ROOT / "tools" / "lora" / n).read_text() for n in ("teacher_thoughts.py", "convert_source.py", "build_whole.py")}
        for n in ("prompt_tail.json", "exclude_eval_repos.json"):
            files[n] = (ROOT / "data" / "lora" / n).read_text()
        files["system_bf.md"] = (ROOT / "submissions" / "e4b_bf" / "prompts" / "system.md").read_text()
        pruned = json.loads(files["prompt_tail.json"])["pruned_top_dirs"]; rendered = {}
        for f in sorted((ROOT / "data" / "lora" / "trees").glob("*.json")):  # GitHub tree listings need a login: rendered here
            d = json.loads(f.read_text())
            if "entries" in d:
                rendered[f'{d["repo"]}@{d["sha"]}'] = harness_tree(d["entries"], pruned)
        blob = base64.b85encode(lzma.compress(json.dumps(rendered).encode(), preset=9 | lzma.PRESET_EXTREME)).decode()
        src = (DATA_SRC.replace("__FILES__", base64.b64encode(json.dumps(files).encode()).decode()).replace("__TREES__", blob)
               .replace("__MODEL__", args.model).replace("__REV__", SRC_REV).replace("__TASKREV__", TASK_REV)
               .replace("__PINS__", json.dumps(TOK_PINS)).replace("__CONVERT__", json.dumps(CONVERT)).replace("__BUILD__", json.dumps(BUILD))
               .replace("__PRUNE__", json.dumps(PRUNE)).replace("__FINISH__", json.dumps(BUILD[BUILD.index("--finish") + 1])))
        compile(src, "data.py", "exec")
        if len(src.encode()) > MAX_SOURCE:
            raise SystemExit(f"kernel source is {len(src.encode())} bytes, over Kaggle's 1 MB cap")
        (kdir / "data.py").write_text(src)
        (kdir / "kernel-metadata.json").write_text(json.dumps({
            "id": DATA_KERNEL, "title": "g4-lora-data", "code_file": "data.py", "language": "python", "kernel_type": "script",
            "is_private": True, "enable_gpu": False, "enable_tpu": False, "enable_internet": True, "docker_image": DOCKER_IMAGE,
            "dataset_sources": [KIT, WHEELHOUSE], "competition_sources": [], "kernel_sources": [],
            "model_sources": [f"google/gemma-4/Other/{args.model}/2"]}, indent=2))
        print(f"data kernel: {len(rendered)} rendered trees, source {len(src.encode())} bytes -> {kdir}")
        if not args.yes:
            print("dry run; rerun with --yes to push")
            return
        out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
        print((out.stdout + out.stderr).strip())
        return
    base = ["--max-context", "32768", "--precompact", "14336"]
    if args.gate:
        configs = [{"tag": "gate_2x2", "shard": 2, "world": 2, "extra": ["--mode", "gate"]},
                   {"tag": "gate_1x4", "shard": 4, "world": 1, "extra": ["--mode", "gate"]}]
    else:
        configs = [{"tag": "train", "shard": args.shard, "world": args.world, "extra": []}]
    if args.variant:
        import shlex
        configs = []
        for v in args.variant:
            head, *opts = shlex.split(v); tag, _, names = head.partition("=")
            if not re.fullmatch(r"[a-z0-9_]+", tag) or not names:
                raise SystemExit(f"--variant {v!r}: expected TAG=ROWS[,ROWS2] [options]")
            configs.append({"tag": tag, "shard": args.shard, "world": args.world, "extra": opts,
                            "rows": names.lstrip("+").split(","), "by_id": names.startswith("+")})
        if len({c["tag"] for c in configs}) != len(configs):
            raise SystemExit("--variant tags must differ")
    run = {"run": args.run, "model": args.model, "pins": PINS, "build_args": BUILD,
           "trainer_args": base + args.trainer, "configs": configs}
    if args.thoughts:
        run["thoughts"] = True
    if args.prune:
        run["prune"] = args.prune
    if args.rows:
        run["rows"] = args.rows.split(",")
    if bool(args.init_kernel) != bool(args.init_ckpt):
        raise SystemExit("--init-kernel and --init-ckpt go together")
    if args.init_kernel:
        if args.init_kernel == f"{USER}/{args.slug}":
            raise SystemExit("a continuation must be pushed under another --slug than the kernel it reads")
        run["init_ckpt"] = args.init_ckpt.strip("/")
    files = {n: (ROOT / "tools" / "lora" / n).read_text() for n in ("build_whole.py", "harness_tree.py", "train_lora.py")}
    for n in ("prompt_tail.json", "exclude_eval_repos.json"):
        files[n] = (ROOT / "data" / "lora" / n).read_text()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:  # finished rows need no listings; a build here needs the kit's 742 only
        if not (args.rows or args.variant):
            for repo, sha in json.loads((ROOT / "data" / "lora" / "tree_pairs.json").read_text()):
                f = ROOT / "data" / "lora" / "trees" / f"{repo.replace('/', '__')}__{sha}.json"
                if f.exists():
                    tf.add(f, arcname=f"trees/{f.name}")
    trees = base64.b64encode(lzma.compress(buf.getvalue(), preset=9 | lzma.PRESET_EXTREME)).decode()
    src = (ROOT / "kaggle" / "lora_runner.py").read_text()
    src = src.replace("__RUN_JSON_B64__", base64.b64encode(json.dumps(run).encode()).decode())
    src = src.replace("__FILES_B64__", base64.b64encode(json.dumps(files).encode()).decode())
    src = src.replace("__TREES_XZ_B64__", trees)
    if len(src.encode()) > MAX_SOURCE:
        raise SystemExit(f"kernel source is {len(src.encode())} bytes, over Kaggle's 1 MB cap")
    compile(src, "lora.py", "exec")
    kdir = ROOT / "dist" / args.slug
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "lora.py").write_text(src)
    meta = {"id": f"{USER}/{args.slug}", "title": args.slug, "code_file": "lora.py", "language": "python",
            "kernel_type": "script", "is_private": True, "enable_gpu": True, "enable_tpu": False,
            "enable_internet": False, "docker_image": DOCKER_IMAGE, "machine_shape": "NvidiaL4", "dataset_sources": [KIT],
            "competition_sources": ["gemma-4-developer-agent"],
            "model_sources": [f"google/gemma-4/Other/{args.model}/2"],
            "kernel_sources": [ENV_KERNEL] + ([args.init_kernel] if args.init_kernel else [])
                              + ([DATA_KERNEL] if (args.thoughts or args.prune or args.rows or args.variant) else [])
                              + [k for k in args.rows_kernel.split(",") if k]}
    (kdir / "kernel-metadata.json").write_text(json.dumps(meta, indent=2))
    print(f"run {args.run}: {[c['tag'] for c in configs]}, trainer args {run['trainer_args']}; source {len(src.encode())} bytes -> dist/{args.slug}")
    if not args.yes:
        print(f"dry run: kernel written to dist/{args.slug}; rerun with --yes to push")
        return
    out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
    print((out.stdout + out.stderr).strip())
    (ROOT / "runs" / "kaggle_lora").mkdir(parents=True, exist_ok=True)
    (ROOT / "runs" / "kaggle_lora" / f"{args.run}.json").write_text(json.dumps(dict(run, slug=args.slug), indent=2))


if __name__ == "__main__":
    main()
