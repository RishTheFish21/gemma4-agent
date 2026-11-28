"""Local approximation of the scorer's verification, for developing the environment repair.

    .venv/bin/python tools/tb_verify.py fastapi_14099 --patch gold --repair bundle_src/env_repair/repair.py

Copies data/extracted/<id> to a scratch workspace, applies the agent patch (gold, empty or a file), optionally
runs a repair script in the workspace the way a skill script would, captures the patch like the harness
(git add -N . ; git diff --binary), strips protected files with the harness's own function, reapplies it on a
clean checkout with the test patch, writes the harness's pytest.ini / conftest header / workspace_paths.pth and
runs the harness's pytest command on a Python 3.13 venv that has the scorer image's package versions.
It is a development aid, not the gate: the real check is tools/kaggle_gate.py --grade-items.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTECTED_RESET = ["conftest.py", "pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"]
PYTEST_INI = """[pytest]
addopts = -p no:anyio
norecursedirs = .* build dist venv
python_classes = Test* *Test
python_files = test_*.py *_test.py
filterwarnings =
    ignore::DeprecationWarning
    ignore::UserWarning
"""


def sh(cmd, cwd, env=None, check=False, inp=None, timeout=None):
    try:
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=check, input=inp,
                              timeout=timeout)
    except subprocess.TimeoutExpired as e:
        return subprocess.CompletedProcess(cmd, 124, (e.stdout or b"").decode("utf-8", "replace") if isinstance(
            e.stdout, bytes) else (e.stdout or ""), "timed out")


def git(ws, *a, inp=None, check=True):
    if inp is not None and not inp.endswith("\n"):
        inp += "\n"  # task patches are stored without the final newline git apply needs
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], ws, check=check, inp=inp)


def write_pth(py: Path, ws: Path):
    sp = next((py.parent.parent / "lib").glob("python3.*/site-packages"))
    paths = [str(ws)] + [str(p) for p in sorted(ws.iterdir()) if p.is_dir() and not p.name.startswith(".")]
    (sp / "workspace_paths.pth").write_text("\n".join(paths) + "\n")


def verify(iid, task, py: Path, scratch: Path, patch_kind="gold", repair: Path | None = None,
           wheels: Path | None = None, verbose=False, stock=False, base_tests=False):
    from swegemma.harness.verification import strip_protected_files_from_patch
    from swegemma.models import extract_test_files_from_patch

    ws = scratch / iid
    shutil.rmtree(ws, ignore_errors=True)
    shutil.copytree(ROOT / "data" / "extracted" / iid, ws, symlinks=True)
    git(ws, "init", "-q")
    (ws / ".git" / "info" / "exclude").write_text("__pycache__/\n*.pyc\n.pytest_cache/\n*.egg-info/\nbuild/\ndist/\n.coverage\n")
    git(ws, "add", "-A")
    git(ws, "commit", "-q", "-m", "base")
    # --- the agent's session: container A has had the fast path run, so pytest.ini/conftest/pth exist
    if not stock:
        write_pth(py, ws)
    env = {**os.environ, "PATH": f"{py.parent}:{os.environ['PATH']}", "PYTHONNOUSERSITE": "1",
           "TB_WHEELS": str(wheels or "")}
    env.pop("PYTHONPATH", None)
    if stock:  # the scorer's SubprocessManager: no editable install and no .pth, only PYTHONPATH=<workspace>
        env["PYTHONPATH"] = str(ws)
    agent = task["patch"] if patch_kind == "gold" else "" if patch_kind == "empty" else Path(patch_kind).read_text()
    if agent.strip():
        git(ws, "apply", "--whitespace=nowarn", "-", inp=agent)
    repair_out = ""
    if repair:
        r = sh([str(py), str(repair), str(ws)], ws, env=env)
        repair_out = (r.stdout + r.stderr).strip()
    git(ws, "add", "-N", ".")
    captured = git(ws, "diff", "--binary", "HEAD").stdout
    # --- verification container
    git(ws, "reset", "-q", "--hard")
    git(ws, "clean", "-q", "-fdx")
    targets = extract_test_files_from_patch(task["test_patch"])
    stripped = strip_protected_files_from_patch(captured, extra_protected_paths=targets) if captured.strip() else ""
    if isinstance(stripped, tuple):
        stripped = stripped[0]
    if stripped.strip():
        a = git(ws, "apply", "--whitespace=nowarn", "-", inp=stripped, check=False)
        if a.returncode:
            return {"resolved": False, "error": "agent patch did not apply: " + a.stderr[-300:], "repair": repair_out}
    if not base_tests:  # base_tests: the checkout's own tests in the same files, i.e. what the agent can run itself
        a = git(ws, "apply", "--whitespace=nowarn", "-", inp=task["test_patch"], check=False)
        if a.returncode:
            return {"resolved": False, "error": "test patch did not apply: " + a.stderr[-300:], "repair": repair_out}
    (ws / "pytest.ini").write_text(PYTEST_INI)
    cf = ws / "conftest.py"
    old = cf.read_text() if cf.exists() else ""
    cf.write_text("# Hermetic test discovery hook for SWE-gemma\n" + ("\n" + old.strip() if old.strip() else "") + "\n")
    if not stock:
        write_pth(py, ws)
    tests = [t for t in targets if Path(t).name != "conftest.py" and t.endswith(".py")] or targets
    if base_tests:
        tests = [t for t in tests if (ws / t).is_file()]
        if not tests:
            return {"resolved": True, "summary": "no test file of the PR exists in the checkout", "repair": repair_out}
    xml = scratch / f"{iid}.xml"
    xml.unlink(missing_ok=True)
    env2 = {**env, "PYTHONSAFEPATH": "1"}
    r = sh([str(py), "-s", "-m", "pytest", *tests, f"--junitxml={xml}", "-p", "no:anyio", "-o", "timeout=0",
            "-o", "python_classes=Test* *Test", "-q"], ws, env=env2, timeout=300)
    out = r.stdout + r.stderr
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-1:] or [""]
    res = {"resolved": r.returncode == 0, "exit": r.returncode, "summary": tail[0][:200], "repair": repair_out,
           "patch_bytes": len(stripped), "patch_files": stripped.count("diff --git ")}
    if verbose:
        res["out"] = out[-6000:]
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--patch", default="gold", help="gold, empty or a patch file")
    ap.add_argument("--repair", type=Path, default=None)
    ap.add_argument("--tasks", default="data/competition/tasks.jsonl")
    ap.add_argument("--py", type=Path, required=True, help="the testbed venv's python")
    ap.add_argument("--scratch", type=Path, required=True)
    ap.add_argument("--wheels", type=Path, default=ROOT / "data/competition/wheels")
    ap.add_argument("-v", action="store_true")
    ap.add_argument("--base-tests", action="store_true", help="run the checkout's own version of the PR's test "
                    "files instead of applying the test patch")
    ap.add_argument("--stock", action="store_true", help="grade the way the scorer's subprocess sandbox does: "
                    "PYTHONPATH=<workspace>, no workspace_paths.pth (use a venv with the image's package versions)")
    a = ap.parse_args()
    tasks = {json.loads(l)["instance_id"]: json.loads(l) for l in open(ROOT / a.tasks)}
    a.scratch.mkdir(parents=True, exist_ok=True)
    n = 0
    for iid in a.ids:
        res = verify(iid, tasks[iid], a.py.absolute(), a.scratch.resolve(), a.patch, a.repair and a.repair.resolve(),
                     a.wheels, a.v, a.stock, a.base_tests)
        n += res["resolved"]
        print(f"{iid:<16} {a.patch[:5]:<5} resolved={res['resolved']!s:<5} {res.get('summary') or res.get('error')}"
              + (f"  | repair: {res['repair'][:160]}" if res.get("repair") else ""), flush=True)
        if a.v:
            print(res.get("out", ""))
    print(f"{n}/{len(a.ids)} resolved")


if __name__ == "__main__":
    main()
