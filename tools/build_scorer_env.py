"""Build and push the CPU notebook rishadsy/g4-scorer-env, whose output the gate notebooks mount offline.

GPU notebooks in this competition can't enable internet, and the gate's sandbox needs three things from outside:
  cpython-3.13.13-linux-x86_64-gnu.tar.gz  python-build-standalone, the same build uv installs on Kaggle
  wheels/      the scorer image's pip packages (competition Dockerfile.public) with their dependencies, pinned to
               the newest version in the task wheel cache, as kaggle/scorer_sandbox.py installs them
  task_extra/  dependencies of shipped task wheels that the public wheel cache lacks (unmet_requirements)
This script resolves exact versions locally, then pushes a tiny CPU notebook (internet on, no GPU quota) that
downloads exactly those files into /kaggle/working/g4-scorer-env. tools/kaggle_gate.py attaches that notebook's
output as a kernel source. (A private dataset would be simpler, but `kaggle datasets create` never finished
registering one for this account.)
    .venv/bin/python tools/build_scorer_env.py          # dry run
    .venv/bin/python tools/build_scorer_env.py --yes    # push; wait for COMPLETE before pushing a gate
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kaggle"))
from scorer_sandbox import IMAGE_PKGS, _newest_in, unmet_requirements  # noqa: E402

KAGGLE = str(ROOT / ".venv" / "bin" / "kaggle")
SLUG = "rishadsy/g4-scorer-env"
PY_BUILD = "cpython-3.13.13-linux-x86_64-gnu"
PLAT = ["--only-binary=:all:", "--implementation", "cp", "--python-version", "3.13", "--abi", "cp313",
        "--abi", "abi3", "--abi", "none", "--platform", "manylinux_2_28_x86_64", "--platform",
        "manylinux_2_17_x86_64", "--platform", "manylinux2014_x86_64", "--platform", "any"]

KERNEL = '''# Built by tools/build_scorer_env.py; downloads the gate sandbox's offline pieces into the notebook output.
import json, subprocess, sys, urllib.request
from pathlib import Path
SPEC = json.loads(%r)
out = Path("/kaggle/working/g4-scorer-env")
for sub in ("wheels", "task_extra"):
    (out / sub).mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", *SPEC["plat"],
                    "--dest", str(out / sub), *SPEC[sub]], check=True)
# astral's mirror answers urllib's default User-Agent with 403; GitHub hosts the same release file
gh = SPEC["python_url"].replace("https://releases.astral.sh/github/", "https://github.com/astral-sh/")
for url in (SPEC["python_url"], gh):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "g4-scorer-env/1.0"})
        with urllib.request.urlopen(req, timeout=300) as r:
            (out / (SPEC["python_build"] + ".tar.gz")).write_bytes(r.read())
        print("python from", url)
        break
    except Exception as e:
        print("failed", url, e)
else:
    raise SystemExit("could not download " + SPEC["python_build"])
for p in sorted(out.rglob("*")):
    if p.is_file():
        print(p.relative_to(out), p.stat().st_size)
'''


def resolve(reqs: list[str], deps: bool) -> list[str]:
    """Exact name==version pins for reqs (with dependencies if deps), as pip resolves them for the scorer."""
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["uvx", "--from", "pip", "pip", "download", "-q", *PLAT, *([] if deps else ["--no-deps"]),
                        "--dest", d, *reqs], check=True)
        return sorted("==".join(w.name.split("-")[:2]) for w in Path(d).glob("*.whl"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    cache = ROOT / "data" / "competition" / "wheels"
    image = [f"{p}=={v}" if (v := _newest_in(cache, p)) else p for p in IMAGE_PKGS] + ["pytest-timeout==2.1.0"]
    listing = subprocess.run(["uv", "python", "list", "--all-platforms", "--all-arches", "--all-versions",
                              "--show-urls"], check=True, capture_output=True, text=True).stdout
    url = next(line.split()[1] for line in listing.splitlines() if line.split() and line.split()[0] == PY_BUILD)
    spec = {"plat": PLAT, "wheels": resolve(image, deps=True), "task_extra": resolve(unmet_requirements(cache), False),
            "python_url": url, "python_build": PY_BUILD}
    print(json.dumps(spec, indent=1))
    kdir = ROOT / "dist" / "g4-scorer-env-kernel"
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "env.py").write_text(KERNEL % json.dumps(spec))
    (kdir / "kernel-metadata.json").write_text(json.dumps({
        "id": SLUG, "title": "g4-scorer-env", "code_file": "env.py", "language": "python", "kernel_type": "script",
        "is_private": True, "enable_gpu": False, "enable_tpu": False, "enable_internet": True,
        "dataset_sources": [], "competition_sources": [], "kernel_sources": [], "model_sources": []}, indent=2))
    if not args.yes:
        print(f"dry run: kernel written to {kdir}; rerun with --yes to push")
        return
    out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
    print((out.stdout + out.stderr).strip())


if __name__ == "__main__":
    main()
