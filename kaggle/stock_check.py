# Kaggle CPU notebook: what does the harness's STOCK subprocess sandbox grade, on the image the host's
# getting-started notebook is pinned to?  The host's notebook builds EvalConfig(sandbox='subprocess',
# wheels_dir=<competition>/wheels), and Evaluator then uses SubprocessManager(timeout_seconds=...). This script
# does exactly that (no DockerSandbox, no CPython 3.13, no extra wheels) and runs, per RUN["phases"]:
#   diag    one session per repo: sys.path, package versions, pytest plugins, an existing test file
#   gold    every task's gold patch (should resolve) and an empty patch (should not), through verify_task
#   repair  gold + repair script (and empty + repair), the script started the way ADK's run_skill_script does
# Built and pushed by tools/stock_gate.py. Results land in /kaggle/working/stock/.

import base64
import glob
import gzip
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN = json.loads(base64.b64decode("__RUN_JSON_B64__"))
REPAIRS = json.loads(gzip.decompress(base64.b64decode("__REPAIRS_B64__")))  # {label: script source}

T0 = time.time()
WORK = Path("/kaggle/working/stock")
WORK.mkdir(parents=True, exist_ok=True)


def log(*a):
    print(f"[{(time.time() - T0) / 60:6.1f}m]", *a, flush=True)


def first(pattern):
    hits = sorted(glob.glob(pattern, recursive=True))
    return Path(hits[0]) if hits else None


os.environ.update({"LITELLM_LOCAL_MODEL_COST_MAP": "True", "TRANSFORMERS_NO_TF": "1", "OTEL_SDK_DISABLED": "true"})
WH = first("/kaggle/input/**/gemma-4-developer-agent-wheelhouse")
COMP = first("/kaggle/input/**/sandbox/setup.py").parent.parent
DATA = Path(next(p for p in sorted(glob.glob("/kaggle/input/**/tasks.jsonl", recursive=True))
                 if RUN["data_slug"] in p)).parent
TASKS = DATA / "tasks.jsonl"
log("phases:", RUN["phases"], "| wheelhouse:", WH, "| comp:", COMP, "| data:", DATA)
log("host python:", sys.version.replace("\n", " "), "|", sys.executable)
log("input dirs:", sorted(str(p) for p in Path("/kaggle/input").glob("*")))
log("comp dir:", sorted(p.name for p in COMP.glob("*")), "| wheels:", len(list((COMP / "wheels").glob("*.whl"))))

# --- harness wheelhouse, the host notebook's own steps ---
for pth in glob.glob("/usr/local/lib/python*/*-packages/*cutlass*.pth"):
    try:
        os.unlink(pth)
    except OSError:
        pass
tmp_whl = Path("/tmp/wheelhouse_install")
tmp_whl.mkdir(exist_ok=True)
for w in WH.glob("*.whl"):
    if "cutlass" in w.name.lower():
        continue
    name = w.name.replace("cu128", "+cu128") if ("cu128" in w.name and "+" not in w.name) else w.name
    if not (tmp_whl / name).exists():
        os.symlink(w, tmp_whl / name)
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall",
                *sorted(str(w) for w in tmp_whl.glob("*.whl"))], check=True)
log("wheelhouse installed")
fz = subprocess.run([sys.executable, "-m", "pip", "list", "--format=freeze"], capture_output=True, text=True).stdout
(WORK / "host_freeze.txt").write_text(fz)
log("host packages:", len(fz.splitlines()))

import asyncio  # noqa: E402
import logging  # noqa: E402

logging.basicConfig(level=logging.WARNING)

# @@GOLD_CHECK@@

from swegemma.sandbox.subprocess import SubprocessManager  # noqa: E402


def stock():
    """The sandbox Evaluator builds for sandbox='subprocess', plus two helpers the check functions use."""
    sb = SubprocessManager(timeout_seconds=300)

    def host_path(sid, p):
        d = sb.sandboxes[sid]
        for pre, key in (("/workspace", "workspace"), ("/tmp", "tmp"), ("/wheels", "wheels")):
            if p == pre or p.startswith(pre + "/"):
                return d[key] / p[len(pre):].lstrip("/")
        return Path(p)

    sb._host_path = host_path
    sb.task_wheels = COMP / "wheels"
    return sb


SAFE = "PYTHONSAFEPATH=1 PYTHONNOUSERSITE=1 python3 -s"
VERSIONS = r'''
import importlib, sys
for m in ["pytest", "pluggy", "starlette", "fastapi", "pydantic", "pydantic_core", "typing_extensions", "anyio",
          "httpx", "httpcore", "h11", "requests", "urllib3", "rich", "pygments", "markdown_it", "attr", "attrs",
          "inline_snapshot", "dirty_equals", "langsmith", "trustme", "pytest_httpbin", "httpbin", "flask",
          "werkzeug", "orjson", "ujson", "multipart", "python_multipart", "email_validator", "yaml", "jinja2",
          "sqlalchemy", "sqlmodel", "pydantic_settings", "pydantic_extra_types", "itsdangerous", "trio",
          "pytest_asyncio", "pytest_cov", "coverage", "xdist", "pytest_mock", "chardet", "charset_normalizer",
          "socks", "brotli", "zstandard", "h2", "click", "typer", "uvicorn", "setuptools", "pip", "executing",
          "asttokens", "black", "ruff", "mypy", "numpy", "PIL", "ipywidgets", "IPython"]:
    try:
        x = importlib.import_module(m)
        print(f"{m:22} {getattr(x, '__version__', '?'):14} {getattr(x, '__file__', '?')}")
    except BaseException as e:
        print(f"{m:22} MISSING        {type(e).__name__}: {str(e)[:110]}")
'''


def diag(sb, tasks_by_id, iid):
    from swegemma.config import EvalConfig
    from swegemma.deduplication import resolve_task_snapshot_paths
    from swegemma.harness.container_setup import (extract_snapshot, install_editable_package,
                                                  install_test_dependencies, setup_baseline_commit,
                                                  setup_container_wheels, setup_git_exclude,
                                                  setup_workspace_test_config)
    task = tasks_by_id[iid]
    out = WORK / "diag"
    out.mkdir(exist_ok=True)
    cfg = EvalConfig(tasks_path=TASKS, snapshots_dir=DATA / "snapshots", results_dir=out, submission_dir=out,
                     models={}, sandbox="subprocess", wheels_dir=COMP / "wheels")
    snap, base, pp = resolve_task_snapshot_paths(DATA / "snapshots", task.instance_id, task.repo)
    lines = []

    def run(label, cmd, keep=3500, timeout=280):
        t = time.time()
        r = sb.exec(sid, cmd, timeout=timeout)
        body = ((r.stdout or "") + (("\n[stderr] " + r.stderr) if r.stderr else "")).strip()
        if len(body) > keep:
            body = body[:keep // 3] + "\n   ...\n" + body[-2 * keep // 3:]
        lines.append(f"### {label} (exit {r.exit_code}, {time.time() - t:.1f}s)\n{body}\n")

    t0 = time.time()
    sid = sb.start()
    try:
        lines.append(f"sandbox dirs: { {k: str(v) for k, v in sb.sandboxes[sid].items()} } start {time.time() - t0:.1f}s\n")
        for name, step in (("wheels", lambda: setup_container_wheels(sb, sid, cfg)),
                           ("extract", lambda: extract_snapshot(sb, sid, snap, patch_path=pp, base_snapshot_path=base)),
                           ("git_exclude", lambda: setup_git_exclude(sb, sid)),
                           ("editable", lambda: install_editable_package(sb, sid)),
                           ("test_deps", lambda: install_test_dependencies(sb, sid, task.repo, config=cfg)),
                           ("test_config", lambda: setup_workspace_test_config(sb, sid, repo=task.repo)),
                           ("baseline", lambda: setup_baseline_commit(sb, sid, "baseline"))):
            t = time.time()
            try:
                step()
                lines.append(f"setup {name}: ok {time.time() - t:.1f}s")
            except Exception as e:
                lines.append(f"setup {name}: {type(e).__name__}: {e}")
        run("sys.path", f"cd /workspace && {SAFE} -c \"import sys; print(sys.version); print(sys.executable); "
                        f"print(sys.prefix, sys.base_prefix); print(chr(10).join(sys.path))\"")
        run("env", "echo PWD=$PWD; echo PYTHONPATH=$PYTHONPATH; echo TMPDIR=$TMPDIR; echo HOME=$HOME; echo PATH=$PATH; "
                   "which python3 python pytest pip git timeout; python3 -m pip --version 2>&1 | tail -1; "
                   "echo wheels: $(ls /wheels 2>/dev/null | wc -l) at /wheels; ls /wheels 2>/dev/null | head -4; "
                   "env | grep -i -e pytest -e kaggle -e swegemma | cut -c1-200 | head -20")
        run("venv site-packages", "for d in /usr/local/bin/../lib/python*/site-packages; do echo $d; ls $d | head -30; "
                                  "for f in $d/*.pth; do echo \"--- $f\"; cat $f; done; done; cat /usr/local/bin/../pyvenv.cfg")
        run("workspace", "cd /workspace && ls -a | head -60; echo '--- pytest.ini'; cat pytest.ini 2>&1; "
                         "echo '--- conftest.py'; head -c 1500 conftest.py 2>&1; echo; echo '--- git'; "
                         "git status --short | head -10; git log --oneline | head -3; cat .git/info/exclude | tail -8")
        (sb._host_path(sid, "/tmp/versions.py")).write_text(VERSIONS)
        run("versions", f"cd /workspace && {SAFE} /tmp/versions.py", keep=9000)
        run("pytest plugins", f"cd /workspace && {SAFE} -c \"from importlib.metadata import entry_points; "
                              f"[print(e.name, '=', e.value) for e in sorted(entry_points(group='pytest11'), key=lambda e: e.name)]\"")
        probe = next((f for f in task.test_files if sb._host_path(sid, "/workspace/" + f).is_file()), None)
        lines.append(f"task test files: {list(task.test_files)} | probe: {probe}\n")
        if probe:
            run("existing test file, the verifier's command",
                f"cd /workspace && {SAFE} -m pytest {probe} -p no:anyio -o timeout=0 -o python_classes=\"Test* *Test\" -q 2>&1 | tail -45")
            run("same, plugin autoload off",
                f"cd /workspace && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 {SAFE} -m pytest {probe} -o timeout=0 -q 2>&1 | tail -25")
        run("import the package", f"cd /workspace && {SAFE} -c \"import {task.repo.split('/')[-1].replace('-', '_')} as m; "
                                  f"print(m.__file__, getattr(m, '__version__', '?'))\" 2>&1 | tail -5")
    finally:
        sb.stop(sid)
    text = f"===== {iid} ({task.repo}) =====\n" + "\n".join(lines)
    (out / f"{iid}.txt").write_text(text)
    print(text, flush=True)


from swegemma.models.task import load_tasks  # noqa: E402

by_id = {t.instance_id: t for t in load_tasks(TASKS)}
ids = [i for i in RUN["task_ids"] if i in by_id]
log("tasks:", len(ids), "of", len(RUN["task_ids"]), "| repos:", sorted({by_id[i].repo for i in ids}))

if "diag" in RUN["phases"]:
    seen = set()
    for i in ids:
        if by_id[i].repo not in seen:
            seen.add(by_id[i].repo)
            try:
                diag(stock(), by_id, i)
            except Exception as e:
                log("diag", i, "failed:", type(e).__name__, e)
    log("diag done")

if "gold" in RUN["phases"]:
    summary = asyncio.run(gold_check(stock(), TASKS, DATA / "snapshots", ids, RUN["concurrency"], WORK / "gold"))  # noqa: F821
    log("gold done:", summary["tasks"] - len(summary["gold_failed"]), "gold resolved of", summary["tasks"],
        "| empty passed:", len(summary["empty_passed"]))

# the way ADK's run_skill_script starts a Python script: materialized in a temp folder, cwd there, argv = [file_path]
ADK_CMD = ("cd /workspace && python3 -c \"import os, runpy, shutil, sys, tempfile; td = tempfile.mkdtemp(); "
           "os.makedirs(td + '/scripts'); shutil.copy('/tmp/repair.py', td + '/scripts/repair.py'); os.chdir(td); "
           "sys.argv = ['scripts/repair.py']; runpy.run_path('scripts/repair.py', run_name='__main__')\"")
if "repair" in RUN["phases"]:
    for label, src in REPAIRS.items():
        kinds = tuple(RUN["repair_kinds"].get(label, ["gold", "empty"]))
        summary = asyncio.run(repair_check(stock(), TASKS, DATA / "snapshots", ids, RUN["concurrency"],  # noqa: F821
                                           WORK / f"repair_{label}", src, kinds=kinds, repair_cmd=ADK_CMD))
        log(f"repair {label} done:", summary["gold_resolved"], "gold resolved of", summary["tasks"],
            "| empty passed:", len(summary["empty_passed"]), "| acted on:", summary["repaired"])
log("all done")
