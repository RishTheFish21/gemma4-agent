# Gate runner, built and pushed by tools/kaggle_gate.py; don't edit the copy in dist/.
#
# mode "ab":   A/B several agent bundles on the same tasks, on Kaggle's L4x4, with the scorer's vLLM settings.
#              Each candidate runs on the same server, one after another; the harness grades each patch.
# mode "gold": CPU only. Grades every task's gold patch (must resolve) and an empty patch (must not) in the same
#              sandbox, to prove the sandbox grades like the scorer before spending GPU time on it.
#
# Tasks run in DockerSandbox (kaggle/scorer_sandbox.py, inlined below): a CPython 3.13 venv with the scorer
# image's packages and the harness's own Docker-path wheel injection, instead of the notebook's Python.
# Structure adapted from g4-evalkit's kaggle/gate_template.py (Apache-2.0, see vendor/g4-evalkit/NOTICE).
# vLLM and context settings follow HARNESS_README sections 3.1 and 7.2.

import base64
import glob
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

RUN = json.loads(base64.b64decode("__RUN_JSON_B64__"))
CANDIDATES_TGZ = "__CANDIDATES_TGZ_B64__"
MODE = RUN.get("mode", "ab")
# "mimic": DockerSandbox below (the harness's Docker paths, replayed with subprocesses).
# "stock": the harness's own SubprocessManager on this machine's Python, exactly what the host's starter notebook
#          builds with EvalConfig(sandbox="subprocess"). s001 (Nov 11) measured it on the scoring image: gold patches
#          resolve 74 of 129 there, and the board agrees with that picture rather than with the Docker one.
BACKEND = RUN.get("backend", "mimic")

T0 = time.time()
# the rented GPU keeps one folder per run (tools/pod_gate.sh sets G4_WORK); Kaggle has only /kaggle/working
WORK = Path(os.environ.get("G4_WORK", "/kaggle/working"))


def log(*a):
    print(f"[{(time.time() - T0) / 60:6.1f}m]", *a, flush=True)


def first(pattern):
    hits = sorted(glob.glob(pattern, recursive=True))
    return Path(hits[0]) if hits else None


# --- inputs ---
os.environ.update({
    "LITELLM_LOCAL_MODEL_COST_MAP": "True", "TRANSFORMERS_NO_TF": "1",
    "VLLM_WORKER_MULTIPROC_METHOD": "spawn", "VLLM_MEMORY_PROFILER_ESTIMATE_CUDAGRAPHS": "1",
    "VLLM_ENGINE_READY_TIMEOUT_S": "1200", "VLLM_NO_USAGE_STATS": "1", "OTEL_SDK_DISABLED": "true",
    "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
})
WH = first("/kaggle/input/**/gemma-4-developer-agent-wheelhouse")
setup_py = first("/kaggle/input/**/sandbox/setup.py")
COMP = setup_py.parent.parent
DATA = Path(next(p for p in sorted(glob.glob("/kaggle/input/**/tasks.jsonl", recursive=True))
                 if RUN["data_slug"] in p)).parent
TASKS = DATA / "tasks.jsonl"
DOCKER_DIR = (first(f"{COMP}/**/imp.py") or COMP).parent
os.environ["KAGGLE_SANDBOX_DIR"] = str(COMP / "sandbox")
log("mode:", MODE, "| wheelhouse:", WH, "| comp:", COMP, "| data:", DATA,
    "| snapshots:", len(list((DATA / "snapshots").glob("*"))), "| image shims:", DOCKER_DIR)

# --- harness wheelhouse (same steps as the host's getting-started notebook) ---
for pth in glob.glob("/usr/local/lib/python*/*-packages/*cutlass*.pth"):
    try:
        os.unlink(pth)
    except OSError:
        pass
tmp_whl = Path("/tmp/wheelhouse")
tmp_whl.mkdir(exist_ok=True)
for w in WH.glob("*.whl"):
    if "cutlass" in w.name.lower():
        continue
    name = w.name.replace("cu128", "+cu128") if ("cu128" in w.name and "+" not in w.name) else w.name
    if not (tmp_whl / name).exists():
        os.symlink(w, tmp_whl / name)
if os.environ.get("G4_SKIP_WHEELHOUSE"):  # rented GPU: its venv keeps the install, and a second run may be using it
    log("wheelhouse install skipped")
else:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall",
                    *sorted(str(w) for w in tmp_whl.glob("*.whl"))], check=True)
    log("wheelhouse installed")

import asyncio  # noqa: E402

# @@SCORER_SANDBOX@@

# @@GOLD_CHECK@@



def stock_sandbox(timeout=300):
    """The starter notebook's sandbox. On Kaggle that is SubprocessManager untouched. On the rented GPU the driver runs
    in its own venv, so the per-task venv is rebuilt from G4_STOCK_PY instead: a standalone CPython 3.12.13 holding the
    scoring image's `pip list` (tools/pod_stock_env.sh), with the image's empty _host_env.pth and its bin dir on PATH
    where the image has /usr/bin."""
    import shutil
    import swegemma.sandbox.subprocess as sp_mod
    stock_py = os.environ.get("G4_STOCK_PY")
    cls = sp_mod.SubprocessManager
    if stock_py:
        class _Sys:  # exec() reads sys.executable for the host bin dir it appends to PATH
            executable = stock_py

            def __getattr__(self, k):
                return getattr(sys, k)
        sp_mod.sys = _Sys()

        # the harness skips its Docker-only install steps by class name, so the subclass keeps the name
        class SubprocessManager(sp_mod.SubprocessManager):
            def start(self):
                sid = super().start()
                v = self.sandboxes[sid]["venv"]
                shutil.rmtree(v)
                subprocess.run([stock_py, "-m", "venv", "--without-pip", "--system-site-packages", "--symlinks",
                                str(v)], check=True)
                for sp_dir in v.glob("lib/python*/site-packages"):
                    (sp_dir / "_host_env.pth").write_text("\n")
                return sid
        cls = SubprocessManager
    sb = cls(timeout_seconds=timeout)

    def host_path(sid, p):  # gold_check.py's helpers, which DockerSandbox provides in the other backend
        d = sb.sandboxes[sid]
        for pre, key in (("/workspace", "workspace"), ("/tmp", "tmp"), ("/wheels", "wheels")):
            if p == pre or p.startswith(pre + "/"):
                return d[key] / p[len(pre):].lstrip("/")
        return Path(p)
    sb._host_path = host_path
    sb.task_wheels = COMP / "wheels"
    return sb


def fresh_sandbox(timeout=300):
    """FreshSWE-Py's scorer-like subprocess sandbox, after the dataset's validation/scripts/run_eval.py: a clean
    CPython 3.13 venv per sandbox holding only the sandbox image's base tools; the dataset's sandbox/setup.py then
    installs the task's pinned lock offline from its wheelhouse. The class is not named SubprocessManager, so the
    harness runs its editable install and setup.py steps, as it does for a container. Commands get the scorer's
    4 GiB address-space cap. pytest stays usable in the agent's sandbox unless RUN["mask_pytest"] is set."""
    import shutil
    import swegemma.sandbox.subprocess as ss
    env_src = None if os.environ.get("G4_WORK") else first("/kaggle/input/**/g4-scorer-env")
    if env_src is not None:
        # Kaggle GPU sessions are offline and may have no uv: CPython 3.13 comes from the g4-scorer-env notebook's
        # output, and the venv is made with the standard library (pip arrives through ensurepip)
        uv = None
        py313 = str(offline_env(env_src, Path("/tmp/scorer_env"))["python"])  # noqa: F821 (inlined above)
    else:
        uv = shutil.which("uv") or "/root/.local/bin/uv"
        py313 = subprocess.run([uv, "python", "find", "3.13"], capture_output=True, text=True).stdout.strip()
        if not py313:
            subprocess.run([uv, "python", "install", "3.13"], check=True, capture_output=True)
            py313 = subprocess.run([uv, "python", "find", "3.13"], capture_output=True, text=True, check=True).stdout.strip()
    wheelhouse = DATA / "wheelhouse"
    Path("/opt/freshswe").mkdir(parents=True, exist_ok=True)
    for name in ("wheelhouse", "locks"):  # the dataset's setup.py reads these fixed paths
        link = Path("/opt/freshswe") / name
        if not link.exists():
            link.symlink_to(DATA / name)
    base_pkgs = ["pip", "pytest", "pytest-timeout==2.1.0", "typer", "pdm-backend", "setuptools", "wheel",
                 "poetry-core", "hatchling", "flit-core", "editables", "hatch-vcs", "hatch-fancy-pypi-readme",
                 "setuptools-scm", "uv-build"]
    if not getattr(ss, "_g4_capped", False):
        orig_exec = ss.execute_subprocess_command

        def capped_exec(command, cwd, env, timeout=300, **kw):
            if isinstance(command, list) and command[:2] == ["/bin/bash", "-c"]:
                command = ["/bin/bash", "-c", f"ulimit -v {4 * 1024 * 1024}; " + command[2]]
            return orig_exec(command, cwd, env, timeout, **kw)
        ss.execute_subprocess_command = capped_exec
        ss._g4_capped = True

    class FreshSandbox(ss.SubprocessManager):
        def __init__(self, timeout_seconds=300):
            super().__init__(timeout_seconds=timeout_seconds, system_site_packages=False)

        def exec(self, sandbox_id, command, *, timeout=None):
            # the per-task environment install is not an agent command: large locks need more than 300 s
            if isinstance(command, str) and command.startswith(("python3 /tmp/setup.py", "python3 /sandbox/setup.py")):
                timeout = max(timeout or 0, 1800)
            return super().exec(sandbox_id, command, timeout=timeout)

        def start(self):
            sid = super().start()
            v = self._sandboxes[sid]["venv"]
            shutil.rmtree(v, ignore_errors=True)
            if uv is None:
                subprocess.run([py313, "-m", "venv", str(v)], check=True, capture_output=True)
                r = subprocess.run([str(v / "bin" / "python"), "-m", "pip", "install", "-q", "--no-index",
                                    "--find-links", str(wheelhouse)] + base_pkgs, capture_output=True, text=True)
            else:
                subprocess.run([uv, "venv", "-q", "--python", py313, "--seed", str(v)], check=True, capture_output=True)
                r = subprocess.run([uv, "pip", "install", "-q", "--python", str(v / "bin" / "python"), "--offline",
                                    "--no-index", "--find-links", str(wheelhouse)] + base_pkgs,
                                   capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("base tools install failed: " + r.stderr[-500:])
            return sid

    if RUN.get("mask_pytest"):  # Container A masks pytest; the harness skips that for subprocess sandboxes
        import swegemma.harness.container_setup as cs
        orig_disable = cs.disable_test_runners_in_sandbox

        def disable_like_container(docker, container_id):
            real = ss.SubprocessManager
            ss.SubprocessManager = type("_NotSubprocess", (), {})
            try:
                return orig_disable(docker, container_id)
            finally:
                ss.SubprocessManager = real
        for mod in list(sys.modules.values()):
            if getattr(mod, "__name__", "").startswith("swegemma") and \
                    getattr(mod, "disable_test_runners_in_sandbox", None) is orig_disable:
                mod.disable_test_runners_in_sandbox = disable_like_container
    sb = FreshSandbox(timeout_seconds=timeout)

    def host_path(sid, p):
        d = sb.sandboxes[sid]
        for pre, key in (("/workspace", "workspace"), ("/tmp", "tmp"), ("/wheels", "wheels")):
            if p == pre or p.startswith(pre + "/"):
                return d[key] / p[len(pre):].lstrip("/")
        return Path(p)
    sb._host_path = host_path
    sb.task_wheels = None
    return sb


if BACKEND == "fresh":
    TASK_WHEELS = None
    PY313 = None
    os.environ["KAGGLE_SANDBOX_DIR"] = str(DATA / "sandbox")  # the dataset's setup.py, not the competition's
    log("backend: fresh (CPython 3.13 venv per sandbox, the task's lock installed by", DATA / "sandbox/setup.py", ")")

    def make_sandbox(**kw):
        kw.pop("archive_dir", None)
        return fresh_sandbox(kw.get("timeout_seconds", 300))
elif BACKEND == "stock":
    TASK_WHEELS = COMP / "wheels"  # what the starter notebook passes as wheels_dir
    PY313 = None
    log("backend: stock SubprocessManager | sandbox python:", os.environ.get("G4_STOCK_PY", sys.executable))

    def make_sandbox(**kw):
        kw.pop("archive_dir", None)
        return stock_sandbox(kw.get("timeout_seconds", 300))
else:
    # GPU notebooks in this competition can't enable internet, so CPython 3.13, the image's packages and the
    # dependencies missing from the public wheel cache (pydantic -> typing-inspection, httpcore -> h11, ...) come
    # from the output of the rishadsy/g4-scorer-env notebook (tools/build_scorer_env.py). Tasks need those
    # dependencies to import, as on the real scorer.
    ENV_SRC = first("/kaggle/input/**/g4-scorer-env")
    if ENV_SRC is None:
        raise SystemExit("rishadsy/g4-scorer-env's output is not attached; push tools/build_scorer_env.py first")
    ENV = offline_env(ENV_SRC, Path("/tmp/scorer_env"))  # noqa: F821 (inlined above)
    log("scorer env:", {k: str(v) for k, v in ENV.items()})
    TASK_WHEELS = Path("/tmp/task_wheels")
    log("task wheels added:", complete_task_wheels(COMP / "wheels", TASK_WHEELS,  # noqa: F821
                                                   extra=ENV["task_extra"], offline=True))
    PY313 = prepare_image_python(TASK_WHEELS, DOCKER_DIR, env=ENV)  # noqa: F821
    log("sandbox:", describe_sandbox(DockerSandbox(PY313, TASK_WHEELS)).replace("\n", " | "))  # noqa: F821

    def make_sandbox(**kw):
        return DockerSandbox(PY313, TASK_WHEELS, **kw)  # noqa: F821

if MODE == "grade":  # CPU only: grade saved patches (e.g. each best-of-N attempt) against the hidden tests
    import gzip
    items = json.loads(gzip.decompress(base64.b64decode(CANDIDATES_TGZ)))
    rows = asyncio.run(grade_patches(make_sandbox(), TASKS, DATA / "snapshots",  # noqa: F821
                                     items, RUN["concurrency"], WORK / "grade"))
    log("done:", sum(r["resolved"] for r in rows), "resolved of", len(rows))
    sys.exit(0)

if MODE == "repair":  # CPU only: does gold + environment repair resolve, and empty + repair not?
    import gzip
    repair_src = gzip.decompress(base64.b64decode(CANDIDATES_TGZ)).decode()
    summary = asyncio.run(repair_check(make_sandbox(), TASKS, DATA / "snapshots",  # noqa: F821
                                       RUN["task_ids"], RUN["concurrency"], WORK / "repair", repair_src))
    log("done:", summary["gold_resolved"], "gold resolved of", summary["tasks"],
        "| empty passed:", len(summary["empty_passed"]))
    sys.exit(0)

if MODE == "gold":
    summary = asyncio.run(gold_check(make_sandbox(), TASKS, DATA / "snapshots",  # noqa: F821
                                     RUN["task_ids"], RUN["concurrency"], WORK / "gold"))
    log("done:", summary["bad"], "bad checks of", summary["checks"])
    sys.exit(0)

# --- A/B mode ---
cand_root = WORK / "candidates"
cand_root.mkdir(parents=True, exist_ok=True)
with tarfile.open(fileobj=io.BytesIO(base64.b64decode(CANDIDATES_TGZ)), mode="r:gz") as tf:
    tf.extractall(cand_root, filter="data")
PROBE_PER_ROW = 12  # target positions asked per validation row, per model
ADAPTER_SRC = {}  # adapter name -> the checkpoint file it was copied from
if RUN.get("adapter_weights"):  # too big for the kernel source: copied from an attached notebook output, by hash
    import hashlib
    import shutil
    have = {}
    for f in sorted(glob.glob("/kaggle/input/**/*.safetensors", recursive=True)):
        if "adapter" in os.path.basename(f) and os.path.getsize(f) < 2**31:
            have[hashlib.sha256(open(f, "rb").read()).hexdigest()] = f
    for rel, digest in RUN["adapter_weights"].items():
        if digest not in have:
            raise SystemExit(f"adapter weights for {rel} (sha256 {digest[:12]}) are not in any attached input; found {len(have)} adapter files")
        (cand_root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(have[digest], cand_root / rel)
        ADAPTER_SRC[Path(rel).parent.name] = have[digest]
        log("adapter weights:", rel, "<-", have[digest])
CANDS = sorted(p for p in cand_root.iterdir() if p.is_dir())
TARGET = RUN["model"]
cfg_json = first(f"/kaggle/input/**/{TARGET}/**/config.json")
if cfg_json is None:
    raise SystemExit(f"model {TARGET} not found under /kaggle/input")
MODEL = cfg_json.parent
log("candidates:", [p.name for p in CANDS], "| model:", MODEL)

import litellm  # noqa: E402
import torch  # noqa: E402
import yaml  # noqa: E402
from adk_submission import VllmConfig, VllmServer, discover_adapters  # noqa: E402
from adk_submission.discovery import infer_adapter_rank  # noqa: E402
from adk_submission.discovery import discover_declared_models  # noqa: E402
from google.adk.agents.context_cache_config import ContextCacheConfig  # noqa: E402
from google.adk.apps._configs import EventsCompactionConfig  # noqa: E402
from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS, EvalConfig, build_submission_limits  # noqa: E402
from swegemma.evaluate import Evaluator  # noqa: E402
from swegemma.results import save_results  # noqa: E402

litellm.drop_params = True

# The harness's run_command is a plain function, so ADK calls it on the event loop: with several sessions
# sharing one loop, a command that hangs until its timeout (r013: three `python3 -c` reproductions of
# infinite-loop bugs, 240 s each) freezes every other session too, and their wall-clock caps keep running.
# The scorer runs one session at a time and has no such coupling, so the gate moves the call to a thread.
# Same name, signature and docstring, hence the same tool declaration for the model.
import functools  # noqa: E402
import swegemma.tools as _sw_tools  # noqa: E402
import swegemma.tools.execution as _sw_exec  # noqa: E402

_make_run_command_sync = _sw_exec.make_run_command


def _make_run_command_threaded(ctx):
    sync_tool = _make_run_command_sync(ctx)

    @functools.wraps(sync_tool)
    async def run_command(command: str) -> dict:
        return await asyncio.to_thread(sync_tool, command)
    return run_command


_sw_tools.make_run_command = _make_run_command_threaded

for cand in CANDS:
    found = discover_declared_models(cand)
    if found != {TARGET}:
        raise SystemExit(f"{cand.name} declares {sorted(found)}, this run serves {TARGET}")
manifests = {c.name: discover_adapters(str(c), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS) for c in CANDS}
# LoRA candidates: every adapter of every candidate is mounted on the one server, under its own name (the agent
# asks for it by that name), so names must be unique across the run's candidates.
LORA = {}
for _c, _m in manifests.items():
    for _name, _info in (getattr(_m, "adapters", None) or {}).items():
        if _name in LORA:
            raise SystemExit(f"adapter name {_name!r} is used by two candidates; give each bundle its own name")
        LORA[_name] = str(_info.path)
if LORA:
    log("lora adapters:", ", ".join(f"{k} (rank {infer_adapter_rank(v)})" for k, v in LORA.items()))

gpus = torch.cuda.device_count()
srv = VllmServer(VllmConfig(
    model=str(MODEL), port=8000, host="127.0.0.1",
    tool_call_parser="gemma4", reasoning_parser="gemma4",
    reasoning_config={"reasoning_start_str": "<|channel>", "reasoning_end_str": "<channel|>"},
    max_model_len=32768, dtype="bfloat16", gpu_memory_utilization=0.90, enable_auto_tool_choice=True,
    scheduler_reserve_full_isl=False, enable_lora=bool(LORA),
    tensor_parallel_size=4 if gpus >= 4 else gpus, startup_timeout=60 * 20,
    # the 12B checkpoint needs this override on the wheelhouse's vLLM (starter notebook: MODEL_VLLM_EXTRA_ARGS)
    extra_args=(("--hf-overrides", '{"architectures": ["Gemma4ForCausalLM"], "model_type": "gemma4"}')
                if "-12b-" in TARGET else ()),
), lora_modules=LORA)
srv.start()
log(f"vllm up ({gpus} gpus)")


def vllm_log_lines(*needles):
    """The server writes to a temp file that stop() deletes; pull out the lines worth keeping (cache size, speed)."""
    try:
        text = Path(srv.log_path).read_text(errors="replace")
    except OSError:
        return []
    return [ln.strip()[-220:] for ln in text.splitlines() if any(n in ln for n in needles)]


for ln in vllm_log_lines("KV cache", "Maximum concurrency", "Model loading took", "model weights took"):
    log("vllm:", ln)


def recall_probe():
    """Does the model know how these libraries were fixed upstream? One reply per task and prompt, no tools:
    P0 = statement + the code the reference fix touches, "write the corrected code"; P1 = the same plus "this is an
    old snapshot of <project>, recall how later releases implement it"; P2 = no code shown at all. The replies are
    saved; scoring against the reference fix (names and lines the statement and the shown code do not contain)
    is done off-line."""
    import random
    import re
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor

    def excerpt(t):
        files, cur = {}, None
        for ln in t["patch"].splitlines():
            if ln.startswith("+++ b/"):
                cur = ln[6:].strip()
            elif ln.startswith("@@") and cur:
                m = re.match(r"@@ -(\d+)(?:,(\d+))? \+", ln)
                if m:
                    files.setdefault(cur, []).append((int(m.group(1)), int(m.group(2) or 1)))
        best = None
        for path, hunks in files.items():
            low = path.lower()
            if not low.endswith(".py") or "test" in low or low.startswith(("docs", "doc/", "scripts", "examples")):
                continue
            hunks = [h for h in hunks if h[0] > 0]
            if hunks and (best is None or len(hunks) > len(best[1])):
                best = (path, hunks)
        if best is None:
            return None
        path, hunks = best
        tgz = DATA / "snapshots" / (t["instance_id"] + ".tgz")
        text = None
        try:
            with tarfile.open(tgz) as tf:
                for m in tf:
                    if m.isfile() and (m.name == path or m.name.endswith("/" + path)):
                        text = tf.extractfile(m).read().decode("utf-8", "replace")
                        break
        except (OSError, tarfile.TarError):
            return None
        if text is None:
            return None
        lines = text.splitlines()
        spans = []
        for s0, n in sorted(hunks)[:3]:
            a, b = max(1, s0 - 25), min(len(lines), s0 + n + 25)
            if spans and a <= spans[-1][1] + 1:
                spans[-1][1] = max(spans[-1][1], b)
            else:
                spans.append([a, b])
        parts, used = [], 0
        for a, b in spans:
            b = min(b, a + max(20, 260 - used))
            parts.append(f"# lines {a}-{b} of {path}\n" + "\n".join(lines[a - 1:b]))
            used += b - a + 1
            if used >= 260:
                break
        return path, "\n\n# ...\n\n".join(parts)

    with urllib.request.urlopen("http://127.0.0.1:8000/v1/models", timeout=60) as r:
        served = json.loads(r.read())["data"][0]["id"]
    budget = float(RUN.get("recall_minutes", 12)) * 60
    rows = [json.loads(line) for line in open(TASKS)]
    random.Random(11).shuffle(rows)
    ask_tail = "(only the functions or blocks that change), as one Python code block. No explanation."
    jobs, late = [], []
    for t in rows:
        ex = excerpt(t)
        if ex is None:
            continue
        path, code = ex
        name = t["repo"].split("/")[-1]
        head = (f"Repository: {t['repo']} (a Python library).\n\nIssue / pull request description:\n"
                f"{t['problem_statement'][:3000]}\n\n")
        shown = f"Current code from `{path}`:\n```python\n{code}\n```\n\n"
        recall = (f"This repository is an older snapshot of the open-source project {name}. The maintainers later merged "
                  f"a change for this. Recall from your knowledge of the later released versions of {name} exactly how "
                  f"they implemented it: the same names, signatures, parameters, messages and behaviour. ")
        jobs.append((t["instance_id"], "P0", path, code, head + shown + "Write the corrected version of the code shown above " + ask_tail))
        jobs.append((t["instance_id"], "P1", path, code, head + shown + recall + "Write that version of the code shown above " + ask_tail))
        late.append((t["instance_id"], "P2", path, "", head + recall + f"The code is not shown. Write from memory how the later "
                     f"versions of {name} implement the relevant functions in `{path}` " + ask_tail))
    jobs += late
    kinds = RUN.get("recall_kinds")
    kinds = [k for k in (kinds or []) if k != "T"] or None
    if kinds and "S" in kinds:  # adapter screen: P0 on the base twice (the probe's own noise) and on every mounted adapter
        p0 = [j for j in jobs if j[1] == "P0"]
        jobs = [(iid, "P0@" + n, path, code, prompt) for n in [served, served + "#2"] + sorted(LORA)
                for (iid, _k, path, code, prompt) in p0]
        kinds = None
    if kinds:  # worked examples: the reference fixes of OTHER public tasks of the same repository, shown before the code
        def src_patch(t, cap):
            keep, cur, on = [], None, False
            for ln in t["patch"].splitlines():
                if ln.startswith("--- a/") or ln.startswith("--- /dev/null"):
                    on = False
                    cur = ln
                    continue
                if ln.startswith("+++ b/"):
                    low = ln[6:].lower()
                    on = low.endswith(".py") and "test" not in low
                    if on:
                        keep += [cur or "", ln]
                    continue
                if on:
                    keep.append(ln)
            return "\n".join(keep)[:cap]

        def words(text):
            return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", text.lower()))

        info = {}
        for t in rows:
            ex = excerpt(t)
            if ex is not None:
                info[t["instance_id"]] = {"t": t, "path": ex[0], "code": ex[1], "w": words(t["problem_statement"][:1500]),
                                          "title": t["problem_statement"].strip().splitlines()[0][:120]}

        def examples(iid, by_file):
            me = info[iid]
            cands = []
            for other, o in info.items():
                if other == iid or o["t"]["repo"] != me["t"]["repo"]:
                    continue
                jac = len(me["w"] & o["w"]) / max(1, len(me["w"] | o["w"]))
                cands.append(((3.0 if (by_file and o["path"] == me["path"]) else 0.0) + jac, other))
            cands.sort(reverse=True)
            out = []
            for _, other in cands[:2]:
                o = info[other]
                out.append(f"### {o['title']}\n```diff\n{src_patch(o['t'], 2200)}\n```")
            return "\n\n".join(out)

        jobs = []
        for kind in kinds:
            for iid, me in info.items():
                t = me["t"]
                shots = examples(iid, by_file=(kind == "E1"))
                if not shots:
                    continue
                head = (f"Repository: {t['repo']} (a Python library).\n\nIssue / pull request description:\n"
                        f"{t['problem_statement'][:3000]}\n\n")
                ref = ("For reference, two other changes the maintainers made in this repository (they show the project's "
                       "conventions; they are not this change):\n\n" + shots + "\n\n")
                shown = f"Current code from `{me['path']}`:\n```python\n{me['code']}\n```\n\n"
                jobs.append((iid, kind, me["path"], me["code"],
                             head + ref + shown + "Write the corrected version of the code shown above " + ask_tail))
    out_dir = WORK / "recall"
    out_dir.mkdir(parents=True, exist_ok=True)
    t0, results = time.time(), []

    def one(job):
        iid, kind, path, code, prompt = job
        if time.time() - t0 > budget:
            return None
        model = kind.split("@", 1)[1].split("#")[0] if "@" in kind else served
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0,
                "max_tokens": int(RUN.get("recall_max_tokens", 900))}
        req = urllib.request.Request("http://127.0.0.1:8000/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                ch = json.loads(r.read())
            msg = ch["choices"][0]["message"]
            return {"instance_id": iid, "kind": kind, "path": path, "shown": code, "content": msg.get("content") or "",
                    "reasoning": (msg.get("reasoning_content") or msg.get("reasoning") or "")[:4000],
                    "finish": ch["choices"][0].get("finish_reason"), "usage": ch.get("usage")}
        except Exception as e:  # one bad reply must not lose the rest
            return {"instance_id": iid, "kind": kind, "path": path, "shown": code, "content": "", "error": repr(e)[:300]}

    with ThreadPoolExecutor(int(RUN.get("recall_threads", 16))) as ex:
        for i, res in enumerate(ex.map(one, jobs)):
            if res is not None:
                results.append(res)
            if i % 20 == 19:
                (out_dir / "outputs.json").write_text(json.dumps(results))
                log(f"recall probe: {len(results)} replies of {len(jobs)} jobs, {(time.time() - t0) / 60:.1f} min")
    (out_dir / "outputs.json").write_text(json.dumps(results))
    toks = sum((r.get("usage") or {}).get("completion_tokens", 0) for r in results)
    log(f"recall probe done: {len(results)} replies of {len(jobs)} jobs, {toks} completion tokens, "
        f"{(time.time() - t0) / 60:.1f} min, {toks / max(1, time.time() - t0):.0f} tok/s over all streams")


def edit_probe():
    """Adapter screen in the served format: every row of edit_probe.json (tools/lora/build_edit_probe.py) is a held-out
    reference-edit trajectory cut just before its first edit_file turn; the base (twice) and every mounted adapter
    write that turn. Scored off-line against the row's reference edits (tools/lora/score_edit_probe.py)."""
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor
    cands = [os.environ.get("G4_EDIT_PROBE"), "/root/g4/edit_probe.json"] + sorted(glob.glob("/kaggle/input/**/edit_probe.json", recursive=True))
    path = next((c for c in cands if c and os.path.isfile(c)), None)
    if not path:
        log("edit probe: edit_probe.json not found, skipped")
        return
    rows = json.load(open(path))
    with urllib.request.urlopen("http://127.0.0.1:8000/v1/models", timeout=60) as r:
        served = json.loads(r.read())["data"][0]["id"]
    out_dir = WORK / "recall"; out_dir.mkdir(parents=True, exist_ok=True)
    budget = float(RUN.get("recall_minutes", 12)) * 60
    jobs = [(row, n) for n in [served, served + "#2"] + sorted(LORA) for row in rows]
    t0, results = time.time(), []

    def one(job):
        row, name = job
        if time.time() - t0 > budget:
            return None
        body = {"model": name.split("#")[0], "prompt": row["prefix"], "max_tokens": int(RUN.get("edit_max_tokens", 1500)),
                "temperature": 0, "add_special_tokens": False, "skip_special_tokens": False, "stop": ["<|tool_response>"]}
        req = urllib.request.Request("http://127.0.0.1:8000/v1/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                ch = json.loads(r.read())
            return {"instance_id": row["id"], "kind": "T@" + name, "content": ch["choices"][0].get("text") or "",
                    "finish": ch["choices"][0].get("finish_reason"), "usage": ch.get("usage")}
        except Exception as e:
            return {"instance_id": row["id"], "kind": "T@" + name, "content": "", "error": repr(e)[:300]}

    with ThreadPoolExecutor(int(RUN.get("recall_threads", 16))) as ex:
        for i, res in enumerate(ex.map(one, jobs)):
            if res is not None:
                results.append(res)
            if i % 40 == 39:
                (out_dir / "edit_outputs.json").write_text(json.dumps(results))
                log(f"edit probe: {len(results)} replies of {len(jobs)} jobs, {(time.time() - t0) / 60:.1f} min")
    (out_dir / "edit_outputs.json").write_text(json.dumps(results))
    toks = sum((r.get("usage") or {}).get("completion_tokens", 0) for r in results)
    log(f"edit probe done: {len(results)} replies of {len(jobs)} jobs ({len(rows)} rows from {path}), {toks} completion tokens, "
        f"{(time.time() - t0) / 60:.1f} min, {sum(1 for r in results if 'error' in r)} errors")


if MODE == "recall":
    _kinds = RUN.get("recall_kinds") or []
    if _kinds != ["T"]:
        recall_probe()
    if "T" in _kinds:
        edit_probe()
    srv.stop()
    log("done")
    sys.exit(0)


def served_nll_probe():
    """Does the server apply an adapter as the trainer did? The trainer leaves its validation rows next to the
    checkpoints (token ids, target spans, and its own per-token NLL at update 0 = no adapter and at each checkpoint).
    The server is asked, for a sample of target positions, for the next-token distribution after the same prefix
    (top 20), with and without the adapter. (`prompt_logprobs` on a whole row needs rows x vocabulary of memory and
    ran the server out of it.)"""
    import random
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor

    def ask(model, ids):
        req = urllib.request.Request("http://127.0.0.1:8000/v1/completions", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"model": model, "prompt": ids, "max_tokens": 1, "temperature": 0,
                                                      "logprobs": 20, "add_special_tokens": False,
                                                      "return_tokens_as_token_ids": True}).encode())
        with urllib.request.urlopen(req, timeout=600) as r:
            top = json.loads(r.read())["choices"][0]["logprobs"]["top_logprobs"][0]
        return {int(k.split(":")[1]): v for k, v in top.items() if k.startswith("token_id:")}

    with urllib.request.urlopen("http://127.0.0.1:8000/v1/models", timeout=60) as r:
        ids_served = [m["id"] for m in json.loads(r.read())["data"]]
    base_name = next((m for m in ids_served if m not in LORA), None)
    out = {"served_models": ids_served, "adapters": {}}
    for name, src in ADAPTER_SRC.items():
        ck = Path(src).parent
        vf = ck.parent / "val_rows.jsonl"
        if not vf.is_file():  # an adapter trained before the trainer kept its rows: rows carried in by a notebook
            carried = sorted(glob.glob("/kaggle/input/**/probe_rows.jsonl", recursive=True))
            vf = Path(carried[0]) if carried else vf
        if name not in LORA or not vf.is_file() or base_name is None:
            continue
        upd = str(int(ck.name.split("-")[-1])) if ck.name.startswith("ckpt-") else None
        jobs = []  # (row, index among the row's targets, position)
        rows = [json.loads(line) for line in list(open(vf))[:16]]
        rng = random.Random(7)
        for ri, row in enumerate(rows):
            pos = [i for a, b in row["spans"] for i in range(a, b)]
            for k in sorted(rng.sample(range(len(pos)), min(PROBE_PER_ROW, len(pos)))):
                jobs.append((ri, k, pos[k]))

        def one(job):
            ri, k, i = job
            ids = rows[ri]["ids"]; rec = {"row": ri, "k": k, "pos": i, "target": ids[i]}
            tn = rows[ri].get("tok_nll") or {}
            rec["trainer_base"] = tn.get("0", [None] * (k + 1))[k] if "0" in tn else None
            rec["trainer_adapter"] = tn[upd][k] if upd in tn else None
            for key, model in (("base", base_name), ("adapter", name)):
                top = None
                for attempt in range(3):
                    try:
                        top = ask(model, ids[:i]); break
                    except Exception as e:
                        rec[key + "_error"] = repr(e)[:120]; time.sleep(2)
                if top is None:
                    continue
                rec.pop(key + "_error", None)
                best = max(top, key=top.get)
                rec["served_" + key] = round(-top[ids[i]], 4) if ids[i] in top else None
                rec[key + "_floor"] = round(-min(top.values()), 4)  # a target outside the top 20 is at least this
                rec[key + "_top1"] = best == ids[i]
            return rec

        t0 = time.time()
        with ThreadPoolExecutor(8) as ex:
            recs = list(ex.map(one, jobs))

        def mean(key, floor=None):
            vals = [(r[key] if r.get(key) is not None else (r.get(floor) if floor else None)) for r in recs]
            vals = [v for v in vals if v is not None]
            return round(sum(vals) / len(vals), 4) if vals else None

        both = [r for r in recs if r.get("served_base") is not None and r.get("served_adapter") is not None]
        summary = {
            "positions": len(recs), "seconds": round(time.time() - t0, 1),
            "errors": sum(1 for r in recs if "base_error" in r or "adapter_error" in r),
            "served_base": mean("served_base", "base_floor"), "served_adapter": mean("served_adapter", "adapter_floor"),
            "trainer_base": mean("trainer_base"), "trainer_adapter": mean("trainer_adapter"),
            "base_top1": mean("base_top1"), "adapter_top1": mean("adapter_top1"),
            "outside_top20": {"base": sum(1 for r in recs if r.get("served_base") is None and "base_floor" in r),
                              "adapter": sum(1 for r in recs if r.get("served_adapter") is None and "adapter_floor" in r)},
            "in_top20_both": {"n": len(both), "served_base": round(sum(r["served_base"] for r in both) / max(1, len(both)), 4),
                              "served_adapter": round(sum(r["served_adapter"] for r in both) / max(1, len(both)), 4)},
        }
        out["adapters"][name] = {"checkpoint": str(ck), "rows_file": str(vf), "summary": summary, "positions": recs}
        (WORK / "probe.json").write_text(json.dumps(out, indent=1))
        log("served NLL probe:", name, summary)


if LORA and ADAPTER_SRC:
    try:
        served_nll_probe()
    except Exception as e:  # a diagnostic: never in the way of the run
        log("served NLL probe failed:", repr(e)[:300])
models = srv.create_model_registry(aliases=[TARGET], model_prefix="openai/", api_key="EMPTY")
limits, gen_constraints = build_submission_limits()

summary = {"run": RUN, "candidates": {}}
for cand in CANDS:
    raw = yaml.safe_load((cand / "eval_config.yaml").read_text()) if (cand / "eval_config.yaml").is_file() else {}
    ev_raw = (raw or {}).get("evaluation", raw or {})
    out = WORK / "results" / cand.name
    eval_cfg = EvalConfig(
        tasks_path=TASKS, snapshots_dir=DATA / "snapshots", results_dir=out, submission_dir=cand,
        models=models, sandbox="subprocess",
        timeout_seconds=int(ev_raw.get("timeout_seconds", 300)),
        # concurrent streams decode slower than the sequential scorer, so the wall-clock cap is stretched
        # by time_scale to give each task about the scorer's token budget
        max_time_minutes=(float(ev_raw["max_time_minutes"]) * RUN["time_scale"]
                          if "max_time_minutes" in ev_raw else None),
        max_tool_calls=int(ev_raw["max_tool_calls"]) if "max_tool_calls" in ev_raw else None,
        max_turns=int(ev_raw["max_turns"]) if "max_turns" in ev_raw else None,
        limits=limits, generation_constraints=gen_constraints, adapter_manifest=manifests[cand.name],
        context_cache_config=ContextCacheConfig(min_tokens=2048, ttl_seconds=1800, cache_intervals=10),
        events_compaction_config=EventsCompactionConfig(
            compaction_interval=15, overlap_size=2, token_threshold=14336, event_retention_size=5),
        graph_dir=str(DATA / "graphs"),
        embeddings_dir=str((DATA if BACKEND == "fresh" else COMP) / "embeddings"),
        wheels_dir=TASK_WHEELS, task_ids=RUN["task_ids"], concurrency=RUN["concurrency"],
        display_mode="quiet",
    )
    t = time.time()
    log(f"== {cand.name}: {len(RUN['task_ids'])} tasks, concurrency {RUN['concurrency']}, budget {ev_raw}")
    ev = Evaluator(eval_cfg)
    if BACKEND != "stock" or os.environ.get("G4_STOCK_PY"):  # stock on Kaggle keeps the Evaluator's own sandbox
        ev.sandbox = ev.docker = make_sandbox(timeout_seconds=eval_cfg.harness.command_timeout_seconds or 300,
                                              archive_dir=WORK / "attempts" / cand.name)
    res = asyncio.run(ev.run())
    save_results(res, out)
    mins = (time.time() - t) / 60
    summary["candidates"][cand.name] = {"minutes": round(mins, 1), "resolved": res.resolved, "tasks": res.total}
    log(f"== {cand.name}: {res.resolved}/{res.total} resolved, {mins:.1f} min")
    speed = vllm_log_lines("Avg generation throughput")
    log("vllm:", speed[-1] if speed else "no throughput line")
    (WORK / "gate_summary.json").write_text(json.dumps(summary, indent=2))

try:  # keep the whole server log next to the results before stop() deletes it
    import shutil as _sh
    _sh.copy(srv.log_path, WORK / "vllm.log")
except OSError:
    pass
srv.stop()
log("done")
