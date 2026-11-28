# Scorer-faithful sandbox for Kaggle notebooks, which can't run Docker.
#
# The scorer runs each task in a python:3.13-slim container (competition Dockerfile.public): pytest and build
# tools from the image, the competition's task wheels unpacked into site-packages by the harness, no PYTHONPATH,
# no network. The stock SubprocessManager instead lets every task see the notebook's own Python 3.12
# site-packages and skips the wheel injection, so tests ran against Kaggle's versions of pydantic, starlette,
# pygments and others, plus their pytest plugins. In r001 that crashed all 31 FastAPI tasks.
#
# DockerSandbox fixes it:
# - Each task venv is built from a uv-managed CPython 3.13 that holds only the Dockerfile's packages.
# - The class is named DockerSandbox and implements extract_archive_to_container, so the harness takes its
#   Docker code paths: the same wheel selection and injection (_ensure_container_site_packages), editable
#   install, setup.py fast path, and strict JUnit checking.
# - Commands run without PYTHONPATH, with pip and uv offline, and with the image's git identity.
#
# Used by kaggle/gate_runner.py and kaggle/gold_runner.py (inlined by the builders), and importable for local tests.

import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from swegemma.sandbox.subprocess import SubprocessManager

SCORER_SP = "/usr/local/lib/python3.13/site-packages"
# competition Dockerfile.public: `pip install pytest pytest-timeout==2.1.0 typer pdm-backend setuptools wheel
# poetry-core hatchling flit-core editables`. Unpinned there, so take the newest version in the task wheel cache.
IMAGE_PKGS = ["pytest", "typer", "pdm-backend", "setuptools", "wheel", "poetry-core", "hatchling", "flit-core",
              "editables"]
EXEC_PREFIX = ("unset PYTHONPATH; export PIP_NO_INDEX=1 UV_OFFLINE=1 GIT_AUTHOR_NAME=Agent "
               "GIT_AUTHOR_EMAIL=agent@eval GIT_COMMITTER_NAME=Agent GIT_COMMITTER_EMAIL=agent@eval; ")


def _norm(name: str) -> str:
    import re
    return re.sub(r"[-_.]+", "_", name).lower()


def unmet_requirements(wheels_dir: Path) -> list[str]:
    """Requirements of the wheels the scorer would inject (newest py3.13-compatible per package) that no wheel in
    the folder satisfies. The public wheel cache misses several, e.g. pydantic 2.13 -> typing-inspection and
    httpcore -> h11, so FastAPI can't even import without them. The real scorer's private cache must have them."""
    import zipfile

    from packaging.requirements import Requirement
    from packaging.version import Version
    from swegemma.harness.container_setup import _deduplicate_wheels

    deduped = _deduplicate_wheels([str(p) for p in Path(wheels_dir).glob("*.whl")])
    have = {_norm(w.name.split("-")[0]): Version(w.name.split("-")[1]) for w in deduped}
    env = {"python_version": "3.13", "python_full_version": "3.13.13", "sys_platform": "linux",
           "platform_system": "Linux", "platform_machine": "x86_64", "implementation_name": "cpython",
           "platform_python_implementation": "CPython", "os_name": "posix", "extra": ""}
    missing: dict[str, Requirement] = {}
    for w in deduped:
        with zipfile.ZipFile(w) as z:
            meta = next(n for n in z.namelist() if n.endswith(".dist-info/METADATA"))
            for line in z.read(meta).decode(errors="ignore").splitlines():
                if not line.startswith("Requires-Dist:"):
                    continue
                r = Requirement(line.split(":", 1)[1].strip())
                if r.marker and not r.marker.evaluate(env):
                    continue
                got = have.get(_norm(r.name))
                if got is None or (r.specifier and got not in r.specifier):
                    key = _norm(r.name)
                    if key in missing:
                        missing[key].specifier &= r.specifier
                    else:
                        r.marker = None
                        missing[key] = r
    return sorted(str(r) for r in missing.values())


def complete_task_wheels(src: Path, dst: Path, pip_python: str | None = None, extra: Path | None = None,
                         offline: bool = False) -> list[str]:
    """dst = src's wheels (symlinked) plus binary wheels for CPython 3.13 / manylinux x86_64 for any unmet
    requirement: first from `extra` (a prepared folder, see offline_env), then, unless offline, downloaded from
    PyPI until none is left. Returns the added wheel file names."""
    import sys
    dst.mkdir(parents=True, exist_ok=True)
    for w in Path(src).glob("*.whl"):
        if not (dst / w.name).exists():
            (dst / w.name).symlink_to(w.resolve())
    before = {p.name for p in dst.glob("*.whl")}
    if extra:
        for w in Path(extra).glob("*.whl"):
            if not (dst / w.name).exists():
                (dst / w.name).symlink_to(w.resolve())
    if offline and (left := unmet_requirements(dst)):
        raise RuntimeError(f"unmet task-wheel requirements and no network: {left}")
    for _ in range(6):
        reqs = unmet_requirements(dst)
        if not reqs:
            break
        subprocess.run([pip_python or sys.executable, "-m", "pip", "download", "-q", "--no-deps",
                        "--only-binary=:all:", "--implementation", "cp", "--python-version", "3.13",
                        "--abi", "cp313", "--abi", "abi3", "--abi", "none",
                        "--platform", "manylinux_2_28_x86_64", "--platform", "manylinux_2_17_x86_64",
                        "--platform", "manylinux2014_x86_64", "--platform", "any",
                        "--dest", str(dst), *reqs], check=True)
    else:
        raise RuntimeError(f"still unmet after downloads: {unmet_requirements(dst)}")
    clear_harness_wheel_cache()
    return sorted({p.name for p in dst.glob("*.whl")} - before)


def clear_harness_wheel_cache() -> None:
    """The harness caches unpacked wheels as <tmp>/swegemma_sp_cache_v8/sp_base.tar, keyed by name only, so a
    tar built from an older wheel set is silently reused. Call after changing the wheel set."""
    from swegemma.harness import container_setup
    shutil.rmtree(Path(tempfile.gettempdir()) / "swegemma_sp_cache_v8", ignore_errors=True)
    container_setup._WHEEL_INDEX_CACHE.clear()


def _newest_in(wheels_dir: Path, pkg: str) -> str | None:
    from packaging.version import Version
    norm = pkg.replace("-", "_").lower()
    vers = []
    for w in Path(wheels_dir).glob("*.whl"):
        name, ver = w.name.split("-")[:2]
        if name.replace("-", "_").lower() == norm:
            try:
                vers.append(Version(ver))
            except Exception:
                pass
    return str(max(vers)) if vers else None


def offline_env(src: Path, dst: Path) -> dict:
    """Materializes the output of the rishadsy/g4-scorer-env notebook (tools/build_scorer_env.py) into dst,
    whether its parts arrive as folders or archives. Returns {"python", "wheels", "task_extra"}.
    GPU notebooks in this competition can't enable internet, so everything prepare_image_python and
    complete_task_wheels would download comes from here."""
    import glob
    import stat
    import tarfile
    src, dst = Path(src), Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    out = {}
    for name in ("wheels", "task_extra"):
        target = dst / name
        if not target.exists():
            dirs = [Path(d) for d in glob.glob(f"{src}/**/{name}", recursive=True)
                    if Path(d).is_dir() and any(Path(d).glob("*.whl"))]
            tars = [Path(t) for t in glob.glob(f"{src}/**/{name}.tar*", recursive=True) if Path(t).is_file()]
            if dirs:
                shutil.copytree(dirs[0], target)
            elif tars:
                target.mkdir()
                with tarfile.open(tars[0]) as tf:
                    tf.extractall(target, filter="data")
                for w in list(target.rglob("*.whl")):  # flatten if the archive kept its folder
                    if w.name.startswith("._"):  # macOS AppleDouble files from a tar made on a Mac
                        w.unlink()
                    elif w.parent != target:
                        w.rename(target / w.name)
            else:
                raise FileNotFoundError(f"no {name}/ wheels under {src}")
        out[name] = target
    py_root = dst / "python"
    if not (py_root / "bin" / "python3.13").exists():
        unpacked = [Path(p) for p in glob.glob(f"{src}/**/bin/python3.13", recursive=True)]
        if unpacked:
            shutil.copytree(unpacked[0].parents[1], py_root, symlinks=True)
        else:
            tgz = next(Path(p) for p in glob.glob(f"{src}/**/cpython-3.13*.tar.gz", recursive=True)
                       if Path(p).is_file())
            # python-build-standalone install_only: python/bin, python/lib, ... System tar, because tarfile's
            # safety filter trips over the archive's terminfo symlinks
            subprocess.run(["tar", "--no-same-owner", "-xzf", str(tgz), "-C", str(dst)], check=True)
        for b in (py_root / "bin").iterdir():  # Kaggle's dataset copy may drop exec bits
            if b.is_file():
                b.chmod(b.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    out["python"] = py_root / "bin" / "python3.13"
    return out


def prepare_image_python(task_wheels: Path, docker_dir: Path | None, version: str = "3.13",
                         env: dict | None = None) -> Path:
    """Installs CPython 3.13 and the Dockerfile's packages into it. Returns the interpreter path.

    With env (from offline_env), works offline from the prepared interpreter and wheels. Without it, needs
    network once (uv's Python download and pytest-timeout). Task commands always run offline afterwards."""
    specs = [f"{p}=={v}" if (v := _newest_in(task_wheels, p)) else p for p in IMAGE_PKGS] + ["pytest-timeout==2.1.0"]
    if env:
        py = Path(env["python"])
        subprocess.run(["uv", "pip", "install", "--offline", "--no-index", "--python", str(py), "--system",
                        "--break-system-packages", "--find-links", str(env["wheels"]),
                        "--find-links", str(task_wheels), *specs], check=True)
    else:
        subprocess.run(["uv", "python", "install", version], check=True)
        py = Path(subprocess.run(["uv", "python", "find", "--managed-python", version], check=True,
                                 capture_output=True, text=True).stdout.strip())
        subprocess.run(["uv", "pip", "install", "--python", str(py), "--system", "--break-system-packages",
                        "--find-links", str(task_wheels), *specs], check=True)
    purelib = Path(subprocess.run([str(py), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                                  check=True, capture_output=True, text=True).stdout.strip())
    for shim in ("imp.py", "telnetlib.py"):  # the Dockerfile copies these into site-packages
        src = docker_dir / shim if docker_dir else None
        if src and src.is_file():
            shutil.copy2(src, purelib / shim)
    return py


class DockerSandbox(SubprocessManager):
    """Subprocess sandbox that behaves like the scorer's container. See the module comment."""

    def __init__(self, python: Path, task_wheels: Path, timeout_seconds: int = 300, base_dir: Path | None = None,
                 archive_dir: Path | None = None):
        super().__init__(timeout_seconds=timeout_seconds, base_dir=base_dir, system_site_packages=False)
        self.python = Path(python)
        self.task_wheels = Path(task_wheels)
        # gate-only instrumentation: keep best-of-N attempt patches (/tmp/attempt<k>.patch) for offline grading
        self.archive_dir = Path(archive_dir) if archive_dir else None

    def stop(self, sandbox_id: str) -> None:
        if self.archive_dir is not None:
            try:
                with self._lock:
                    paths = dict(self._sandboxes.get(sandbox_id) or {})
                patches = sorted(p for p in (paths.get("tmp") or Path("/nonexistent")).glob("attempt*.patch")
                                 if not p.name.endswith(".clean.patch"))
                if patches:
                    dst = self.archive_dir / sandbox_id
                    dst.mkdir(parents=True, exist_ok=True)
                    for p in patches:
                        shutil.copy2(p, dst / p.name)
                    revs = subprocess.run(["git", "-C", str(paths["workspace"]), "rev-list", "--max-count=20",
                                           "HEAD"], capture_output=True, text=True).stdout
                    (dst / "revs.txt").write_text(revs)
            except Exception as e:  # never let instrumentation break a run
                print("archive failed:", sandbox_id, e)
        super().stop(sandbox_id)

    @staticmethod
    def _site(paths) -> Path:
        return next(paths["venv"].glob("lib/python3.*/site-packages"))

    def start(self) -> str:
        sid = uuid.uuid4().hex[:12]
        root = Path(tempfile.mkdtemp(prefix=f"swegemma_sandbox_{sid}_", dir=self.base_dir))
        (root / "workspace").mkdir()
        (root / "tmp").mkdir()
        (root / "wheels").symlink_to(self.task_wheels.resolve(), target_is_directory=True)  # the image's /wheels
        # --system-site-packages exposes only the 3.13 "image" packages, never the notebook's own Python
        subprocess.run([str(self.python), "-m", "venv", "--system-site-packages", "--without-pip", str(root / "venv")],
                       check=True, capture_output=True)
        # The image has /usr/local/bin/pytest (3.13). The venv has no console scripts, and the base interpreter's
        # may be missing (uv writes them to the build prefix of a hand-unpacked python-build-standalone), so a
        # bare `pytest` would fall through to the notebook's own pytest on 3.12. Give the venv its own.
        for name in ("pytest", "py.test"):
            w = root / "venv" / "bin" / name
            w.write_text('#!/bin/sh\nexec python3 -m pytest "$@"\n')
            w.chmod(0o755)
        with self._lock:
            self._sandboxes[sid] = {"root": root, "workspace": root / "workspace", "tmp": root / "tmp",
                                    "wheels": root / "wheels", "venv": root / "venv"}
            if self._default_sandbox_id is None:
                self._default_sandbox_id = sid
        return sid

    def _host_path(self, sid: str, p: str) -> Path:
        with self._lock:
            paths = dict(self._sandboxes[sid])
        if p == SCORER_SP or p.startswith(SCORER_SP + "/"):
            return self._site(paths) / p[len(SCORER_SP):].lstrip("/")
        for name in ("workspace", "tmp", "wheels"):
            if p == f"/{name}" or p.startswith(f"/{name}/"):
                return paths[name] / p[len(name) + 2:]
        return paths["root"] / p.lstrip("/")

    def exec(self, sandbox_id, command, *, timeout=None):
        with self._lock:
            paths = dict(self._sandboxes[sandbox_id])
        command = command.replace(SCORER_SP, str(self._site(paths)))
        # SubprocessManager's PATH is venv/bin, then the notebook's own bin dirs. The venv has no console
        # scripts, so a bare `pytest` used to fall through to Kaggle's pytest on Python 3.12 (14 of 53 agent
        # test runs in r002). In the scorer image /usr/local/bin/pytest is the 3.13 one: put the 3.13
        # interpreter's bin dir (pytest, pip, ...) right after the venv.
        path = f'export PATH="{paths["venv"] / "bin"}:{self.python.parent}:$PATH"; '
        return super().exec(sandbox_id, EXEC_PREFIX + path + command, timeout=timeout)

    def _untar(self, sid: str, dst: str, src_args: list[str], stdin=None) -> bool:
        target = self._host_path(sid, dst)
        target.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["tar", "--no-same-owner", *src_args, "-C", str(target)], stdin=stdin, capture_output=True)
        return r.returncode == 0

    # Docker-only hooks the harness looks for with hasattr/getattr
    def extract_archive_to_container(self, container_id: str, archive_path: Path, dst_dir: str = "/workspace") -> bool:
        archive_path = Path(archive_path)
        if not archive_path.exists():
            raise FileNotFoundError(f"Archive path {archive_path} does not exist")
        mode = "-xzf" if archive_path.name.endswith((".gz", ".tgz")) else "-xf"
        return self._untar(container_id, dst_dir, ["--unlink-first", mode, str(archive_path)])

    def _stream_tar_via_exec_socket(self, container_id: str, tar_stream, target_dir: str) -> bool:
        with tempfile.NamedTemporaryFile(suffix=".tar") as f:
            shutil.copyfileobj(tar_stream, f)
            f.flush()
            return self._untar(container_id, target_dir, ["-xf", f.name])


def describe_sandbox(sb: DockerSandbox) -> str:
    """One sandbox's Python, sys.path and pytest plugins, for the run log."""
    sid = sb.start()
    try:
        r = sb.exec(sid, "python3 -c \"import sys; print(sys.version.split()[0]); print(sys.path)\"; "
                         "python3 -m pytest --version 2>&1; pytest --version 2>&1; "
                         "python -c \"import sys; print('python', sys.version.split()[0])\"; "
                         "python3 -c \"import importlib.metadata as m; "
                         "print('pytest11:', sorted(d.metadata['Name'] for d in m.distributions() "
                         "if any(e.group == 'pytest11' for e in d.entry_points)))\"")
        return (r.stdout + r.stderr).strip()
    finally:
        sb.stop(sid)
