"""Carry a locally built rows file to Kaggle inside a private CPU notebook (no dataset): the file is embedded
xz-compressed in the notebook's source (1 MB cap) and written to /kaggle/working under the given name, so a training
notebook that lists this one as a kernel source finds it under /kaggle/input.

    .venv/bin/python -I tools/kaggle_rows.py data/lora/native_comp.jsonl --name rows_native_comp.jsonl          # dry run
    .venv/bin/python -I tools/kaggle_rows.py data/lora/native_comp.jsonl --name rows_native_comp.jsonl --yes

Rows of my own sessions repeat the same task prompts and file contents, so they compress about 40x.
"""
from __future__ import annotations

import argparse, base64, hashlib, json, lzma, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KAGGLE = str(ROOT / ".venv" / "bin" / "kaggle")
USER = "rishadsy"
SRC = '''# Writes __NAME__ (training rows built locally by tools/lora/) into /kaggle/working. Built by tools/kaggle_rows.py.
import base64, hashlib, lzma
data = lzma.decompress(base64.b85decode("__BLOB__"))
assert hashlib.sha256(data).hexdigest() == "__SHA__"
with open("/kaggle/working/__NAME__", "wb") as f:
    f.write(data)
print("wrote __NAME__", len(data), "bytes, sha256", "__SHA__"[:16], "lines", data.count(b"\\n"))
'''


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path); ap.add_argument("--name", required=True, help="file name on Kaggle (rows_*.jsonl)")
    ap.add_argument("--slug", default="g4-rows", help="notebook to push (one file per notebook)")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    data = a.file.read_bytes(); sha = hashlib.sha256(data).hexdigest()
    blob = base64.b85encode(lzma.compress(data, preset=9 | lzma.PRESET_EXTREME)).decode()
    src = SRC.replace("__BLOB__", blob).replace("__SHA__", sha).replace("__NAME__", a.name)
    compile(src, "rows.py", "exec")
    print(f"{a.file}: {len(data)} bytes, sha256 {sha[:16]} -> source {len(src.encode())} bytes")
    if len(src.encode()) > 1_000_000:
        raise SystemExit("over Kaggle's 1 MB source cap: split the rows file")
    kdir = ROOT / "dist" / a.slug
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "rows.py").write_text(src)
    (kdir / "kernel-metadata.json").write_text(json.dumps({
        "id": f"{USER}/{a.slug}", "title": a.slug, "code_file": "rows.py", "language": "python", "kernel_type": "script",
        "is_private": True, "enable_gpu": False, "enable_tpu": False, "enable_internet": False,
        "dataset_sources": [], "competition_sources": [], "kernel_sources": []}, indent=2))
    if not a.yes:
        print(f"dry run: kernel written to dist/{a.slug}; rerun with --yes to push (private, CPU)")
        return
    out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
    print((out.stdout + out.stderr).strip())


if __name__ == "__main__":
    main()
