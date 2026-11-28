"""Submit a bundle to the competition. It only takes notebook submissions, so this:

1. zips the bundle (agent.yaml at the archive root) and validates the unzipped copy (tools/validate_bundle.py);
2. writes a tiny CPU notebook that only decodes the zip into /kaggle/working/submission.zip;
3. pushes it as a private kernel, waits for it to finish, then submits that kernel version.

    .venv/bin/python tools/kaggle_submit.py submissions/main31b -m "message"           # dry run: build + validate
    .venv/bin/python tools/kaggle_submit.py submissions/main31b -m "message" --yes     # push and submit

Only one submission can be pending at a time, and a failed run still uses the slot.

LoRA bundles: adapter weights are too big for the kernel source, so they travel in a private Kaggle dataset
(--adapter-dataset rishadsy/<slug>). The kernel embeds the bundle without `*.safetensors`, finds each weights file
under /kaggle/input by its sha256 and adds it to submission.zip. The dry run stages the dataset folder in
dist/adapter_dataset/ and uploads nothing; --yes creates the dataset or adds a version, waits for it, then pushes.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KAGGLE = str(ROOT / ".venv" / "bin" / "kaggle")
COMP = "gemma-4-developer-agent"
USER = "rishadsy"
SLUG = "g4-submit"

KERNEL_LORA = '''# Writes /kaggle/working/submission.zip: an embedded bundle plus adapter weights from an attached dataset.
# Built by tools/kaggle_submit.py.
import base64, glob, hashlib, io, json, os, zipfile
data = base64.b64decode("__B64__")
assert hashlib.sha256(data).hexdigest() == "__SHA__"
WEIGHTS = json.loads(\'\'\'__WEIGHTS__\'\'\')  # path in the bundle -> [sha256, bytes]
found = {}
for f in glob.glob("/kaggle/input/**/*.safetensors", recursive=True):
    size = os.path.getsize(f)
    for arc, (sha, n) in WEIGHTS.items():
        if arc not in found and size == n and hashlib.sha256(open(f, "rb").read()).hexdigest() == sha:
            found[arc] = f
missing = sorted(set(WEIGHTS) - set(found))
assert not missing, f"adapter weights not found under /kaggle/input: {missing}"
with zipfile.ZipFile("/kaggle/working/submission.zip", "w", zipfile.ZIP_DEFLATED) as out:
    src = zipfile.ZipFile(io.BytesIO(data))
    for info in src.infolist():
        out.writestr(info, src.read(info))
    for arc, f in sorted(found.items()):
        out.write(f, arc, compress_type=zipfile.ZIP_STORED)
names = zipfile.ZipFile("/kaggle/working/submission.zip").namelist()
assert "agent.yaml" in names and all(a in names for a in WEIGHTS)
print("wrote submission.zip", os.path.getsize("/kaggle/working/submission.zip"), "bytes,", len(names), "files, adapters", sorted(WEIGHTS), "(bundle __NAME__)")
'''

KERNEL = '''# Writes /kaggle/working/submission.zip from an embedded bundle. Built by tools/kaggle_submit.py.
import base64, hashlib
data = base64.b64decode("__B64__")
assert hashlib.sha256(data).hexdigest() == "__SHA__"
with open("/kaggle/working/submission.zip", "wb") as f:
    f.write(data)
print("wrote submission.zip", len(data), "bytes, sha256 __SHA__ (bundle __NAME__)")
'''


def run(*cmd: str, check: bool = True) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = (p.stdout + p.stderr).strip()
    if check and p.returncode:
        raise SystemExit(f"failed: {' '.join(cmd)}\n{out}")
    return out


def weights_of(bundle: Path) -> list[Path]:
    return sorted(p for p in bundle.rglob("*.safetensors") if p.is_file())


def build_zip(bundle: Path, out: Path, with_weights: bool = True) -> bytes:
    files = sorted(p for p in bundle.rglob("*") if p.is_file() and p.name != ".DS_Store")
    if not (bundle / "agent.yaml").is_file():
        raise SystemExit(f"{bundle}: no agent.yaml at the root")
    if not with_weights:
        files = [p for p in files if p.suffix != ".safetensors"]
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            info = zipfile.ZipInfo(str(p.relative_to(bundle)), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, p.read_bytes())
    return out.read_bytes()


def validate(zip_path: Path) -> None:
    with tempfile.TemporaryDirectory() as d:
        zipfile.ZipFile(zip_path).extractall(d)
        print(run(str(ROOT / ".venv" / "bin" / "python"), str(ROOT / "tools" / "validate_bundle.py"), d))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle")
    ap.add_argument("-m", "--message", required=True)
    ap.add_argument("--yes", action="store_true", help="actually push the kernel and submit")
    ap.add_argument("--adapter-dataset", help="private dataset (user/slug) that carries the bundle's adapter weights")
    ap.add_argument("--adapter-kernel", help="our own kernel (user/slug) whose output already holds the adapter weights; "
                    "nothing is uploaded, the submit kernel mounts that output and picks the file by sha256")
    args = ap.parse_args()

    bundle = Path(args.bundle).resolve()
    zip_path = ROOT / "dist" / f"{bundle.name}.zip"
    weights = weights_of(bundle)
    if weights and not (args.adapter_dataset or args.adapter_kernel):
        raise SystemExit("bundle has LoRA weights: pass --adapter-kernel rishadsy/<slug> (a kernel whose output holds them) "
                         "or --adapter-dataset rishadsy/<slug> (a private dataset that carries them)")
    if args.adapter_dataset and args.adapter_kernel:
        raise SystemExit("pass one of --adapter-kernel / --adapter-dataset")
    full = build_zip(bundle, zip_path)
    print(f"{zip_path.relative_to(ROOT)}: {len(full)} bytes, sha256 {hashlib.sha256(full).hexdigest()[:16]}")
    validate(zip_path)
    if len(full) > 3 * 2**30:
        raise SystemExit("bundle is over the 3 GiB limit")

    kdir = ROOT / "dist" / "kernel"
    kdir.mkdir(parents=True, exist_ok=True)
    datasets: list[str] = []
    kernels: list[str] = []
    ddir = ROOT / "dist" / "adapter_dataset"
    if weights:
        lean = ROOT / "dist" / f"{bundle.name}.lean.zip"
        data = build_zip(bundle, lean, with_weights=False)
        sha = hashlib.sha256(data).hexdigest()
        table = {}
        if ddir.exists():
            shutil.rmtree(ddir)
        for w in weights:
            arc = str(w.relative_to(bundle)); raw = w.read_bytes(); h = hashlib.sha256(raw).hexdigest()
            table[arc] = [h, len(raw)]
            if args.adapter_dataset:
                dst = ddir / bundle.name / arc; dst.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(w, dst)
            print(f"adapter weights {arc}: {len(raw)} bytes, sha256 {h[:16]}")
        if args.adapter_dataset:
            (ddir / "dataset-metadata.json").write_text(json.dumps({
                "title": args.adapter_dataset.split("/")[1], "id": args.adapter_dataset, "licenses": [{"name": "other"}]}, indent=2))
        src = (KERNEL_LORA.replace("__B64__", base64.b64encode(data).decode()).replace("__SHA__", sha)
               .replace("__WEIGHTS__", json.dumps(table)).replace("__NAME__", bundle.name))
        if args.adapter_dataset:
            datasets = [args.adapter_dataset]
        else:
            kernels = [args.adapter_kernel]
    else:
        data = full; sha = hashlib.sha256(data).hexdigest()
        src = KERNEL.replace("__B64__", base64.b64encode(data).decode()).replace("__SHA__", sha).replace("__NAME__", bundle.name)
    (kdir / "submit.py").write_text(src)
    (kdir / "kernel-metadata.json").write_text(json.dumps({
        "id": f"{USER}/{SLUG}", "title": SLUG, "code_file": "submit.py", "language": "python",
        "kernel_type": "script", "is_private": True, "enable_gpu": False, "enable_tpu": False,
        "enable_internet": False, "dataset_sources": datasets, "competition_sources": [COMP], "kernel_sources": kernels,
    }, indent=2))
    if not args.yes:
        print("dry run: kernel written to dist/kernel; rerun with --yes to push and submit")
        if weights and args.adapter_dataset:
            print(f"dry run: dataset folder staged in dist/adapter_dataset for {args.adapter_dataset} (private); nothing uploaded")
        if weights and args.adapter_kernel:
            print(f"dry run: the submit kernel would mount the output of {args.adapter_kernel}; nothing uploaded")
        return

    if weights and args.adapter_dataset:
        exists = "404" not in run(KAGGLE, "datasets", "status", args.adapter_dataset, check=False) and \
            "ready" in run(KAGGLE, "datasets", "status", args.adapter_dataset, check=False).lower()
        if exists:
            print(run(KAGGLE, "datasets", "version", "-p", str(ddir), "-m", f"{bundle.name} {sha[:12]}", "--dir-mode", "zip"))
        else:
            print(run(KAGGLE, "datasets", "create", "-p", str(ddir), "--dir-mode", "zip"))  # private by default
        for _ in range(90):
            time.sleep(10)
            st = run(KAGGLE, "datasets", "status", args.adapter_dataset, check=False)
            if "ready" in st.lower():
                break
        else:
            raise SystemExit("adapter dataset was not ready in 15 minutes: " + st)
        time.sleep(30)  # a new version takes a moment to become the one kernels mount

    pushed = run(KAGGLE, "kernels", "push", "-p", str(kdir))
    print(pushed)
    m = re.search(r"version\s+(\d+)", pushed, re.I)
    for _ in range(120):
        time.sleep(10)
        status = run(KAGGLE, "kernels", "status", f"{USER}/{SLUG}", check=False)
        print(status.splitlines()[-1] if status else "")
        if re.search(r"COMPLETE|complete", status):
            break
        if re.search(r"ERROR|error|CANCEL", status):
            raise SystemExit("kernel failed: " + status)
    else:
        raise SystemExit("kernel did not finish in 20 minutes")
    cmd = [KAGGLE, "competitions", "submit", COMP, "-k", f"{USER}/{SLUG}", "-f", "submission.zip", "-m", args.message]
    if m:
        cmd += ["-v", m.group(1)]
    print(run(*cmd))
    print(run(KAGGLE, "competitions", "submissions", COMP, check=False).splitlines()[:4])


if __name__ == "__main__":
    main()
