#!/usr/bin/env python3
"""FreshSWE sandbox setup: drop-in replacement for the competition's sandbox/setup.py.

The swegemma harness copies this file into every sandbox container and runs it (``python3 setup.py [--fast-path]
<repo>``) before the agent starts and again before verification. It:

1. finds the task's base commit from the snapshot's root commit message (``base <sha>``);
2. installs that task's pinned environment (``/opt/freshswe/locks/<sha>.txt``) offline from the wheelhouse baked
   into the freshswe-sandbox image, once per container;
3. installs /workspace in editable mode without dependencies;
4. writes workspace_paths.pth, pytest.ini and the root conftest.py header exactly as the competition's setup.py does.

Steps 3-4 follow the competition's sandbox/setup.py (Apache-2.0, Google - The Gemma 4 Developer Agent Competition).
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from pathlib import Path

WHEELHOUSE = Path(os.environ.get("FRESHSWE_WHEELHOUSE", "/opt/freshswe/wheelhouse"))
LOCKS = Path(os.environ.get("FRESHSWE_LOCKS", "/opt/freshswe/locks"))


def site_packages() -> Path | None:
    import site
    for p in site.getsitepackages():
        c = Path(p)
        if c.exists() and os.access(c, os.W_OK):
            return c
    return None


def base_sha(ws: Path) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(ws), "log", "--format=%s"], capture_output=True, text=True,
                             check=False).stdout
    except OSError:
        return None
    for line in out.splitlines()[::-1]:
        if line.startswith("base ") and len(line.split()[1]) == 40:
            return line.split()[1]
    return None


def install_lock(ws: Path) -> None:
    sha = base_sha(ws)
    sp = site_packages()
    if not sha or sp is None:
        print("freshswe: no base commit found; skipping pinned environment", file=sys.stderr)
        return
    marker = sp / f".freshswe_env_{sha}"
    lock = LOCKS / f"{sha}.txt"
    if marker.exists() or not lock.exists():
        return
    res = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-index", f"--find-links={WHEELHOUSE}",
                          "--no-build-isolation", "-r", str(lock)], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        # install line by line so one unavailable pin cannot block the rest
        for req in lock.read_text().splitlines():
            if req.strip():
                subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-index", "--no-deps",
                                f"--find-links={WHEELHOUSE}", req], capture_output=True, check=False)
    marker.write_text(lock.read_text())


def setup_git_exclude(ws: Path) -> None:
    f = ws / ".git" / "info" / "exclude"
    f.parent.mkdir(parents=True, exist_ok=True)
    rules = "__pycache__/\n*.pyc\n.pytest_cache/\n*.egg-info/\nbuild/\ndist/\n.coverage\n"
    existing = f.read_text(errors="replace") if f.exists() else ""
    add = [r for r in rules.splitlines() if r not in existing]
    if add:
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(("\n" if existing else "") + "\n".join(add) + "\n")


def install_editable(ws: Path) -> None:
    """Editable install, offline: isolated build from the wheelhouse first (it holds every declared build
    backend with its dependencies), then the competition's --no-build-isolation form."""
    env = {**os.environ, "SETUPTOOLS_SCM_PRETEND_VERSION": os.environ.get("SETUPTOOLS_SCM_PRETEND_VERSION", "99.0.0"),
           "PIP_FIND_LINKS": str(WHEELHOUSE), "PIP_NO_INDEX": "1"}
    base = [sys.executable, "-m", "pip", "install", "-q", "--no-index", f"--find-links={WHEELHOUSE}", "--no-deps"]
    for extra in ([], ["--no-build-isolation"]):
        res = subprocess.run(base + extra + ["-e", str(ws)], capture_output=True, text=True, check=False, env=env)
        if res.returncode == 0:
            return
    print("freshswe: editable install failed:\n" + (res.stdout + res.stderr)[-1500:], file=sys.stderr)


def configure_pytest_ini(ws: Path) -> None:
    ini = ws / "pytest.ini"
    existing = ini.read_text(errors="replace") if ini.exists() else ""
    addopts, norecurse = "--import-mode=importlib -p no:anyio", ".* build dist venv"
    if "[pytest]" in existing:
        lines, has_a, has_n = [], False, False
        for line in existing.splitlines():
            if line.strip().startswith("addopts"):
                has_a = True
                cur = line.split("=", 1)[1] if "=" in line else ""
                for o in addopts.split():
                    if o not in cur:
                        line = line.rstrip() + " " + o
            elif line.strip().startswith("norecursedirs"):
                has_n = True
                for d in norecurse.split():
                    if d not in line:
                        line = line.rstrip() + " " + d
            lines.append(line)
        if not has_a:
            lines.append(f"addopts = {addopts}")
        if not has_n:
            lines.append(f"norecursedirs = {norecurse}")
        content = "\n".join(lines) + "\n"
    else:
        content = (f"[pytest]\naddopts = {addopts}\nnorecursedirs = {norecurse}\npython_classes = Test* *Test\n"
                   "python_files = test_*.py *_test.py\nfilterwarnings =\n    ignore::DeprecationWarning\n"
                   "    ignore::UserWarning\n" + (("\n" + existing) if existing.strip() else ""))
    with contextlib.suppress(OSError):
        ini.write_text(content, encoding="utf-8")


def configure_conftest(ws: Path) -> None:
    c = ws / "conftest.py"
    existing = c.read_text(errors="replace") if c.exists() else ""
    header = "# Standard test discovery hook for SWE-gemma public benchmark\n"
    if header.strip() not in existing:
        with contextlib.suppress(OSError):
            c.write_text(header + (existing + "\n" if existing else ""), encoding="utf-8")


def fast_path(ws: Path) -> None:
    sp = site_packages()
    if sp is not None:
        paths = [str(ws)] + [str(s) for s in sorted(ws.iterdir()) if s.is_dir() and not s.name.startswith(".")]
        with contextlib.suppress(OSError):
            (sp / "workspace_paths.pth").write_text("\n".join(paths) + "\n")
    configure_pytest_ini(ws)
    configure_conftest(ws)


def main() -> None:
    args = sys.argv[1:]
    ws = Path("/workspace") if Path("/workspace").exists() else Path.cwd()
    if "--workspace" in args:
        ws = Path(args[args.index("--workspace") + 1])
    ws = ws.resolve()
    setup_git_exclude(ws)
    install_lock(ws)
    install_editable(ws)
    fast_path(ws)


if __name__ == "__main__":
    main()
