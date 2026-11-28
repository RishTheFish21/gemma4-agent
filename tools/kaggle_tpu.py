"""Train LoRA variants on Kaggle's TPU quota (v5e-8, separate from the GPU quota) with kaggle/tpu_runner.py.

Rows come from our own notebooks' outputs (rishadsy/g4-lora-data, rishadsy/g4-rows-native, ...), as for the GPU trainer.
Checkpoints land in <run>/<tag>/out/ckpt-000NN, the layout tools/build_lora.py and the gate expect.

    .venv/bin/python -I tools/kaggle_tpu.py --run tz1 --slug g4-tpu \
        --rows-kernel rishadsy/g4-rows-native-ho,rishadsy/g4-lora-data \
        --variant "n1=+rows_native_comp_ho.jsonl lr=5e-5 alpha=16 epochs=1 save_every=10" \
        --variant "p1=rows_v3_plan_bf.jsonl lr=2e-5 alpha=8 epochs=0.1 save_every=20"        # dry run
    ... --yes                                                                                # push (private, TPU)

A variant is TAG=ROWS[,ROWS2] followed by key=value options (lr alpha rank epochs save_every val_frac val_max max_len
max_minutes max_updates seed only_before modules tier think phase). `+ROWS` keeps every row of the file; without it one row per issue is kept.

One TPU session at a time is allowed and the queue can take a day, so a push can carry further jobs, each run in its own
process after the first (another model, mesh or bucket set):

    --then "run=tz31 model=gemma-4-31b-it-qat-w4a16-ct buckets=8192,14336 mesh=2,4 minutes=70 ram_gb=100 tmp_gb=80 :: s8=rows_v3_plan_bf.jsonl max_len=8192 max_updates=4"

The session needs internet (it installs Tunix and qwix), which Kaggle allows for a TPU training notebook.
"""
from __future__ import annotations

import argparse, base64, json, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KAGGLE = str(ROOT / ".venv" / "bin" / "kaggle")
USER = "rishadsy"
# the TPU image other people's notebooks ran on 2026-11-19; the older 23e6d700... one (public run of 11-14) sat QUEUED for 18 h
TPU_IMAGE = "gcr.io/kaggle-private-byod/python-tpuvm@sha256:271436187e16d0c8fa051669469fdb1bd3aac010303dc452a605d73eba27b42f"
DEFAULTS = {"lr": 2e-5, "alpha": 8.0, "rank": 16, "epochs": 1.0, "save_every": 20, "val_frac": 0.02, "val_max": 8,
            "max_len": 0, "max_minutes": 600.0, "max_updates": 0, "seed": 42,
            "only_before": 0, "modules": "", "tier": "", "think": "", "phase": ""}  # only_before=N: run the variant only if the job is younger than N minutes (a fallback)
# Tunix is pinned to the commit the local dry run used; jax is pinned so a newer image cannot move it.
PIP = {"first": ["git+https://github.com/google/tunix@390a208f202e0d654dbe4fd79ce18413fbb8ff06", "git+https://github.com/google/qwix"],
       "pins": ["jax==0.11.0", "libtpu==0.0.44.1"], "pins_no_deps": ["qwix==0.1.8"]}
E4B = "gemma-4-e4b-it-qat-w4a16-ct"
GRACE_MIN = 25  # a job is killed this long after its own time limit (a hang would otherwise lose the session's output)

BOOT = '''# Kaggle TPU session: runs each job of kaggle/tpu_runner.py in its own process (built by tools/kaggle_tpu.py).
import base64, json, os, shutil, subprocess, sys, threading, time
SRC = base64.b64decode("__SRC_B64__").decode()
JOBS = json.loads(base64.b64decode("__JOBS_B64__"))
GRACE = __GRACE__
T0 = time.time()
os.makedirs("/kaggle/working", exist_ok=True)
for i, run in enumerate(JOBS):
    path = "/tmp/tpu_job_%d.py" % i
    with open(path, "w") as f:
        f.write(SRC.replace("__RUN" + "_JSON_B64__", base64.b64encode(json.dumps(run).encode()).decode()))
    print("##### job %d: %s %s mesh %s buckets %s, %d variants (session at %.0f min)" % (
        i, run["run"], run["model"], run["mesh"], run["buckets"], len(run["variants"]), (time.time() - T0) / 60), flush=True)
    p = subprocess.Popen([sys.executable, "-u", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    killer = threading.Timer((float(run["minutes"]) + GRACE) * 60, p.kill)
    killer.daemon = True; killer.start()
    with open("/kaggle/working/%s.log" % run["run"], "w") as lf:
        for line in p.stdout:
            print(line, end="", flush=True); lf.write(line); lf.flush()
    rc = p.wait(); killer.cancel()
    print("##### job %d exit %s (session at %.0f min)" % (i, rc, (time.time() - T0) / 60), flush=True)
    nxt = JOBS[i + 1] if i + 1 < len(JOBS) else None
    if nxt is None or nxt["model"] != run["model"] or nxt["deq_dir"] != run["deq_dir"]:
        shutil.rmtree(run["deq_dir"], ignore_errors=True)
print("##### all jobs done at %.0f min" % ((time.time() - T0) / 60), flush=True)
'''


def parse_variant(text: str) -> dict:
    head, *opts = text.split()
    tag, rows = head.split("=", 1)
    v = dict(DEFAULTS, tag=tag, by_id=rows.startswith("+"), rows=rows.lstrip("+").split(","))
    for o in opts:
        k, val = o.split("=", 1)
        assert k in DEFAULTS, f"unknown option {k} (known: {sorted(DEFAULTS)})"
        v[k] = val if isinstance(DEFAULTS[k], str) else type(DEFAULTS[k])(float(val)) if isinstance(DEFAULTS[k], int) else float(val)
    assert v["tag"].isidentifier() and all(r.endswith(".jsonl") for r in v["rows"]), v
    return v


def make_job(run: str, model: str, buckets: str, mesh: str, minutes: float, variants: list[str], need: dict) -> dict:
    vs = [parse_variant(v) for v in variants]
    assert vs and len({v["tag"] for v in vs}) == len(vs), "a job needs variants with distinct tags"
    ref_cfg = json.loads((ROOT / "data/lora/peft_reference_config.json").read_text())
    e4b = "e4b" in model
    return {"run": run, "model": model, "variants": vs, "buckets": [int(x) for x in buckets.split(",")],
            "mesh": [int(x) for x in mesh.split(",")], "chunk": 256, "minutes": float(minutes), "pip": PIP, "need": need,
            "deq_dir": "/tmp/bf16_" + model.replace("-", "_"),
            "exclude_repos": json.loads((ROOT / "data/lora/exclude_eval_repos.json").read_text()),
            "ref_shapes": json.loads((ROOT / "data/lora/peft_reference_shapes.json").read_text()) if e4b else None,
            "ref_rank": int(ref_cfg["r"]),
            "ref_config": ref_cfg if e4b else dict(ref_cfg, base_model_name_or_path="google/" + model)}


def parse_then(text: str, defaults: dict) -> dict:
    head, *variants = [x.strip() for x in text.split("::")]
    o = dict(defaults)
    for kv in head.split():
        k, val = kv.split("=", 1)
        assert k in o, f"unknown job option {k} (known: {sorted(o)})"
        o[k] = val
    return make_job(o["run"], o["model"], o["buckets"], o["mesh"], float(o["minutes"]), variants,
                    {"ram_gb": float(o["ram_gb"]), "tmp_gb": float(o["tmp_gb"])})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--slug", default="g4-tpu")
    ap.add_argument("--variant", action="append", required=True)
    ap.add_argument("--rows-kernel", required=True, help="comma list of notebooks (user/slug) whose outputs hold the rows files")
    ap.add_argument("--model", default=E4B)
    ap.add_argument("--buckets", default="9216,14336", help="padded lengths (multiples of 256); rows longer than the last are dropped")
    ap.add_argument("--mesh", default="4,2", help="(fsdp, tp) over the 8 chips; the first number is the rows per update")
    ap.add_argument("--minutes", type=float, default=660, help="no new update or variant once the job has run this long")
    ap.add_argument("--then", action="append", default=[], help="a further job: 'run=.. model=.. buckets=.. mesh=.. minutes=.. "
                    "ram_gb=.. tmp_gb=.. :: variant :: variant' (unset options are taken from the first job)")
    ap.add_argument("--image", default=TPU_IMAGE)
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()

    jobs = [make_job(a.run, a.model, a.buckets, a.mesh, a.minutes, a.variant, {})]
    base = {"run": a.run, "model": a.model, "buckets": a.buckets, "mesh": a.mesh, "minutes": a.minutes, "ram_gb": 0, "tmp_gb": 0}
    jobs += [parse_then(t, base) for t in a.then]
    assert len({j["run"] for j in jobs}) == len(jobs), "each job needs its own run name (its output folder)"
    total = sum(j["minutes"] + GRACE_MIN for j in jobs)
    assert total <= 510, f"jobs can take {total:.0f} min with the kill margin; a TPU session is 9 h, keep 30 min spare"
    runner = (ROOT / "kaggle" / "tpu_runner.py").read_text()
    assert runner.count("__RUN_JSON_B64__") == 1
    for j in jobs:  # each job's script must at least compile
        compile(runner.replace("__RUN_JSON_B64__", base64.b64encode(json.dumps(j).encode()).decode()), "tpu_runner.py", "exec")
    src = (BOOT.replace("__SRC_B64__", base64.b64encode(runner.encode()).decode())
           .replace("__JOBS_B64__", base64.b64encode(json.dumps(jobs).encode()).decode()).replace("__GRACE__", str(GRACE_MIN)))
    compile(src, "tpu.py", "exec")
    kdir = ROOT / "dist" / a.slug
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "tpu.py").write_text(src)
    models = list(dict.fromkeys(j["model"] for j in jobs))
    (kdir / "kernel-metadata.json").write_text(json.dumps({
        "id": f"{USER}/{a.slug}", "title": a.slug, "code_file": "tpu.py", "language": "python", "kernel_type": "script",
        "is_private": True, "enable_gpu": False, "enable_tpu": True, "enable_internet": True,
        "docker_image": a.image, "machine_shape": "TpuV5E8", "dataset_sources": [], "competition_sources": [],
        "kernel_sources": a.rows_kernel.split(","), "model_sources": [f"google/gemma-4/Other/{m}/2" for m in models]}, indent=2))
    for j in jobs:
        print(f"job {j['run']}: {j['model']} mesh {j['mesh']} buckets {j['buckets']} {j['minutes']:g} min; " + "; ".join(
            f"{v['tag']}={'+' if v['by_id'] else ''}{','.join(v['rows'])} lr {v['lr']:g} alpha {v['alpha']:g} "
            f"epochs {v['epochs']:g} save {v['save_every']}" + (f" max_len {v['max_len']}" if v["max_len"] else "")
            + (f" max_updates {v['max_updates']}" if v["max_updates"] else "") + (f" modules {v['modules']}" if v["modules"] else "") + "".join(f" {k} {v[k]}" for k in ("tier", "think", "phase") if v[k])
            for v in j["variants"]))
    print(f"source {len(src.encode())} bytes -> dist/{a.slug}; rows from {a.rows_kernel}; up to {total:.0f} min with kill margins")
    if not a.yes:
        print("dry run: rerun with --yes to push (private, TPU v5e-8, internet on)")
        return
    out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
    print((out.stdout + out.stderr).strip())


if __name__ == "__main__":
    main()
