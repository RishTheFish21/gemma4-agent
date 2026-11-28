# LoRA training on Kaggle's L4x4, built and pushed by tools/kaggle_lora.py; don't edit the copy in dist/.
#
# Free-GPU replacement for the rented pod (tools/pod_lora.sh). The training environment (the versions the trainer's
# gate passed with) is installed offline from the g4-lora-env notebook's wheels.
# Training rows are rebuilt here from the public kit dataset with tools/lora/build_whole.py; the directory trees it
# needs (public GitHub listings) travel inside this file. A 24 GB card cannot hold E4B (15 GB in bf16) plus a
# 15-22k-token row, so each trainer process spreads the layers over RUN["shard"] cards, and RUN["world"] processes
# share every update.
import base64
import glob
import io
import json
import lzma
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

RUN = json.loads(base64.b64decode("__RUN_JSON_B64__"))
FILES = json.loads(base64.b64decode("__FILES_B64__"))
TREES_XZ = "__TREES_XZ_B64__"
T0 = time.time()
WORK = Path("/kaggle/working") / RUN["run"]
WORK.mkdir(parents=True, exist_ok=True)
L = Path("/tmp/lora")
L.mkdir(exist_ok=True)


def log(*a):
    print(f"[{(time.time() - T0) / 60:6.1f}m]", *a, flush=True)


def sh(cmd, **kw):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, **kw)
    return r.returncode, (r.stdout + r.stderr)


cfgs = [p for p in sorted(glob.glob("/kaggle/input/**/config.json", recursive=True)) if RUN["model"] in p]
MODEL = Path(cfgs[0]).parent
KIT = Path(sorted(glob.glob("/kaggle/input/**/lora_external_A.jsonl", recursive=True))[0]).parent
log("model:", MODEL, "| kit:", KIT)
log(sh(["nvidia-smi", "--query-gpu=index,name,memory.total", "--format=csv,noheader"])[1].strip().replace("\n", " | "))

# --- training environment ---
# The L4x4 machine is only offered to notebooks attached to the competition, and those cannot enable internet, so
# the wheels come from the output of the CPU notebook rishadsy/g4-lora-env (tools/kaggle_lora.py --env).
VENV = Path("/tmp/tvenv")
uv = shutil.which("uv")
wheel_dirs = sorted({str(Path(w).parent) for w in glob.glob("/kaggle/input/**/torch-*.whl", recursive=True)})
OFFLINE = ["--no-index", "--find-links", wheel_dirs[0]] if wheel_dirs else []
log("wheels:", wheel_dirs[0] if wheel_dirs else "none attached, installing from PyPI", "| uv:", uv)
if uv:
    code, out = sh([uv, "venv", "-q", "--python", sys.executable, VENV])
    assert code == 0, out[-800:]
    code, out = sh([uv, "pip", "install", "-q", "--python", VENV / "bin" / "python", *(["--offline"] if OFFLINE else []),
                    *OFFLINE, *RUN["pins"]])
else:
    code, out = sh([sys.executable, "-m", "venv", VENV])
    if code == 0:
        code, out = sh([VENV / "bin" / "python", "-m", "pip", "install", "-q", *OFFLINE, *RUN["pins"]])
    else:  # no ensurepip in the image: an empty venv, filled by the image's own pip
        shutil.rmtree(VENV, ignore_errors=True)
        code, out = sh([sys.executable, "-m", "venv", "--without-pip", VENV])
        assert code == 0, out[-800:]
        code, out = sh([sys.executable, "-m", "pip", "--python", VENV / "bin" / "python", "install", "-q", *OFFLINE, *RUN["pins"]])
log("environment install:", "ok" if code == 0 else "FAILED", "(uv)" if uv else "(pip)", out[-1500:] if code else "")
assert code == 0
PY = VENV / "bin" / "python"
code, out = sh([PY, "-c", "import torch, transformers, peft, compressed_tensors\n"
                "from transformers import Gemma4ForCausalLM, Gemma4TextConfig\n"
                "print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.device_count(), "
                "'transformers', transformers.__version__, 'peft', peft.__version__)"])
log(out.strip()[-400:])
assert code == 0

# --- files and rows ---
for name, text in FILES.items():
    (L / name).write_text(text)
(L / "trees").mkdir(exist_ok=True)
with tarfile.open(fileobj=io.BytesIO(lzma.decompress(base64.b64decode(TREES_XZ)))) as tf:
    tf.extractall(L, filter="data")
log("trees:", len(list((L / "trees").glob("*.json"))))
ROWS = L / "rows.jsonl"


def gather_rows(names, dest, by_id=False):
    """Finished rows from an attached notebook output (rishadsy/g4-lora-data), several files concatenated: an issue that
    is in two files is taken from the first (by_id: only exact duplicates of a row id are dropped)."""
    seen = set(); n_rows = 0
    with dest.open("w") as fo:
        for name in names:
            hits = sorted(glob.glob("/kaggle/input/**/" + name, recursive=True))
            assert hits, name + " is not in any attached input"
            for line in open(hits[0]):
                d = json.loads(line); key = d["id"] if by_id else d["issue"]
                if key not in seen:
                    seen.add(key); fo.write(line); n_rows += 1
            log("rows:", hits[0], os.path.getsize(hits[0]), "bytes; kept so far", n_rows)
    assert n_rows > 50, n_rows
    return dest


if RUN.get("rows"):  # no build here
    gather_rows(RUN["rows"], ROWS)
elif any(c.get("rows") for c in RUN["configs"]):
    pass  # every variant brings its own rows
else:
    THINK = []
    if RUN.get("thoughts") or RUN.get("prune"):  # teacher text / patch files per trajectory, from rishadsy/g4-lora-data
        hits = sorted(glob.glob("/kaggle/input/**/thoughts.jsonl", recursive=True))
        assert hits, "thoughts.jsonl is not in any attached input"
        THINK = ["--meta", hits[0]] + (["--think"] if RUN.get("thoughts") else []) + (["--prune", RUN["prune"]] if RUN.get("prune") else [])
        log("teacher meta:", hits[0], os.path.getsize(hits[0]), "bytes", THINK[2:])
    code, out = sh([PY, L / "build_whole.py", "--tok", MODEL, "--kit", KIT, "--out", ROWS, *RUN["build_args"],
                    "--tail", L / "prompt_tail.json", "--trees", L / "trees", *THINK], cwd=L)
    log("rows:", "ok" if code == 0 else "FAILED", out.strip()[-900:])
    assert code == 0 and ROWS.stat().st_size > 1_000_000
    (WORK / "build_whole.log").write_text(out)


def train(tag, shard, world, extra, rows=None):
    """One training (or gate) run: `world` processes, each on `shard` cards. Returns True if every process exits 0."""
    init = []
    if RUN.get("init_ckpt"):  # continue from a checkpoint in the mounted output of an earlier training notebook
        hits = [p for p in sorted(glob.glob("/kaggle/input/**/adapter_model.safetensors", recursive=True))
                if str(Path(p).parent).endswith(RUN["init_ckpt"])]
        assert hits, "checkpoint not found under /kaggle/input: " + RUN["init_ckpt"]
        init = ["--init-adapter", str(Path(hits[0]).parent)]
        log(tag, "continuing from", hits[0], os.path.getsize(hits[0]), "bytes")
    common = [str(PY), str(L / "train_lora.py"), "--model", str(MODEL), "--kit", str(KIT), "--whole", str(rows or ROWS), *init,
              "--exclude-repos", str(L / "exclude_eval_repos.json"), "--chunk-attn", "--shard", str(shard),
              "--world", str(world), *RUN["trainer_args"], *extra]
    procs = []
    for r in range(world):
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=",".join(str(r * shard + i) for i in range(shard)))
        out_dir = WORK / tag / ("out" if r == 0 else f"out_rank{r}")
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        logf = open(WORK / tag / f"train_rank{r}.log", "w")
        procs.append((subprocess.Popen(common + ["--rank-id", str(r), "--out", str(out_dir)], env=env, stdout=logf,
                                       stderr=subprocess.STDOUT), logf))
    log(tag, "started:", world, "process(es) x", shard, "card(s)")
    seen = 0
    while True:
        codes = [p.poll() for p, _ in procs]
        lines = (WORK / tag / "train_rank0.log").read_text(errors="replace").splitlines()
        for ln in lines[seen:]:
            if '"stage"' in ln and ('"update"' not in ln or '"update": 1,' in ln or '0, "of"' in ln or '5, "of"' in ln):
                log(tag, ln[:600])
        seen = len(lines)
        if any(c not in (None, 0) for c in codes):  # one died: the others would wait for it forever
            for p, _ in procs:
                if p.poll() is None:
                    p.kill()
            break
        if all(c == 0 for c in codes):
            break
        time.sleep(20)
    for p, f in procs:
        p.wait()
        f.close()
    codes = [p.returncode for p, _ in procs]
    log(tag, "exit codes:", codes)
    for r in range(world):
        tail = (WORK / tag / f"train_rank{r}.log").read_text(errors="replace").splitlines()[-6:]
        if codes[r]:
            log(tag, f"rank {r} tail:", " || ".join(t[:500] for t in tail))
    return all(c == 0 for c in codes)


results = {}
for cfg in RUN["configs"]:
    own = gather_rows(cfg["rows"], L / f"rows_{cfg['tag']}.jsonl", by_id=bool(cfg.get("by_id"))) if cfg.get("rows") else None
    results[cfg["tag"]] = train(cfg["tag"], cfg["shard"], cfg["world"], cfg.get("extra", []), rows=own)
    (WORK / "summary.json").write_text(json.dumps({"run": RUN, "results": results, "minutes": round((time.time() - T0) / 60, 1)}, indent=1))
    if results[cfg["tag"]] and RUN.get("first_success_only"):
        break
(WORK / "summary.json").write_text(json.dumps({"run": RUN, "results": results, "minutes": round((time.time() - T0) / 60, 1)}, indent=1))
log("done:", results)
