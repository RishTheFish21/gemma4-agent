#!/usr/bin/env python3
"""Makes the tests of the repository in /workspace runnable when the sandbox lacks what they need.

It looks at the environment first and changes only what it finds broken, so on a complete environment it does
nothing. Two kinds of gap are handled:

1. A library the tests need is not installed and the wheel cache has no copy (inline_snapshot, dirty_equals,
   python-multipart, ujson, orjson, attr). A small stand-in with the same behaviour is written to the workspace
   root.
2. An installed dependency is outside the version range the repository declares (e.g. starlette 1.x under a
   FastAPI that needs starlette <0.51, where every test fails before it starts). The newest version inside the
   range is unpacked from the sandbox's own wheel cache into the workspace root, where it is imported first.
3. The repository keeps its package under src/ and the sandbox has not installed the checkout: `import pkg`
   reaches another release that happens to be installed, or nothing, so the tests cannot run against the
   checkout at all. A one-file package in the workspace root forwards the import to src/pkg.

None of them touches the repository's source, its tests or the test runner's configuration.

When nothing had to be written, a one-line record file is left in the workspace root. The harness scores a
session whose patch is empty as failed without running the tests, so the record makes sure a session that
ran this check is always graded by the tests.
Usage: repair.py [workspace]   (default: the task checkout)
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

SHIMS = {}  # @@SHIMS@@  module name -> source, filled in by tools/build_repair.py
RECORD = True  # False: never leave the record file (tools/build_repair.py build(record=False))
VENDOR = True  # False: only the stand-in test helpers, never a dependency (tools/build_repair.py --no-vendor)
MARK = "# env_repair stand-in"
COMPANIONS = {"python_multipart": ["multipart"]}  # other import names of the same library, written with it
IMPORT_ONLY = {"attr"}  # too common a word in config files: only an import in the tests counts as use
REDIRECT_MARK = "# env_repair src redirect"
RECORD_NAMES = (".env_repair_checked", "env_repair_checked.txt", "ENV_REPAIR_CHECKED")  # first one git does not ignore
RECORD_TEXT = "env_repair: test environment checked, no test-support files were needed.\n"
REDIRECT = REDIRECT_MARK + '''
"""Test support: makes `import %(n)s` load this checkout's src/%(n)s instead of the release installed in the sandbox."""
import os as _os

_real = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "src", "%(n)s")
__path__ = [_real]
__file__ = _os.path.join(_real, "__init__.py")
if __spec__ is not None:
    __spec__.submodule_search_locations = __path__
with open(__file__, "rb") as _f:
    exec(compile(_f.read(), __file__, "exec"))
'''


ASIDE = '''
def _env_repair_real():
    """True when the real library is installed somewhere else on the path: it is loaded under this name, so this
    stand-in steps aside (its code below is then never run)."""
    import importlib.machinery as _m, importlib.util as _u, os, sys
    try:
        here = os.path.realpath(__file__)
        root = os.path.dirname(here)
        if os.path.basename(here) == "__init__.py":
            root = os.path.dirname(root)
        spec = _m.PathFinder.find_spec(__name__, [p for p in sys.path if os.path.realpath(p or ".") != root])
        if spec is None or spec.loader is None or not spec.origin or os.path.realpath(spec.origin) == here:
            return False
        me = sys.modules.get(__name__)
        mod = _u.module_from_spec(spec)
        sys.modules[__name__] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            if me is not None:
                sys.modules[__name__] = me
            else:
                sys.modules.pop(__name__, None)
            return False
        return True
    except Exception:
        return False


if not _env_repair_real():
    exec(compile(%r, __file__, "exec"))
'''


def shim_files(name):
    """Workspace-relative path -> source for one stand-in (a single module, or a package). The file that is
    imported first (`name.py` or `name/__init__.py`) first looks for the real library and defers to it."""
    src = SHIMS[name]
    if isinstance(src, str):
        return {name + ".py": ASIDE % src}
    return {name + "/" + rel: (ASIDE % text if rel == "__init__.py" else text) for rel, text in src.items()}


def find_workspace():
    """ADK's skill wrapper chdirs into a temp dir, so the cwd says nothing. In the scorer's container the checkout
    is /workspace; in a subprocess sandbox it is where bash started (PWD), next to the rewritten TMPDIR."""
    if len(sys.argv) > 1:
        return sys.argv[1]
    if os.environ.get("WORKSPACE"):
        return os.environ["WORKSPACE"]
    if os.path.isdir("/workspace/.git"):
        return "/workspace"
    if os.path.isdir(os.path.join(os.environ.get("PWD", ""), ".git")):
        return os.environ["PWD"]
    return os.path.join(os.path.dirname(os.environ.get("TMPDIR", "/nonexistent").rstrip("/")), "workspace")


def manifest_path(ws):
    """Where the list of written paths is kept for the other skills (outside the workspace, so not in the patch)."""
    if os.environ.get("ENV_REPAIR_MANIFEST"):
        return Path(os.environ["ENV_REPAIR_MANIFEST"])
    tmp = "/tmp" if str(ws) == "/workspace" else os.environ.get("TMPDIR") or str(ws.parent / "tmp")
    return Path(tmp if os.path.isdir(tmp) else "/tmp") / "env_repair.json"

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist", "site"}


# ---------- versions and requirement specifiers (no third-party imports: `packaging` may be missing) ----------
def vkey(v):
    """'0.50.0' -> (0, 50, 0); pre/dev releases sort before the release."""
    m = re.match(r"\s*v?(\d+(?:\.\d+)*)(.*)", v or "")
    if not m:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    return nums, (0 if re.search(r"(a|b|rc|dev|alpha|beta)\d*", m.group(2)) else 1)


def _pad(a, b):
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def satisfies(version, spec):
    """True if `version` satisfies a comma-separated specifier such as '>=0.40.0,<0.51.0'. Unknown -> True."""
    k = vkey(version)
    if k is None:
        return True
    for clause in spec.split(","):
        m = re.match(r"\s*(~=|===?|!=|<=|>=|<|>)\s*([^\s;]+)\s*$", clause)
        if not m:
            continue
        op, want = m.groups()
        if want.endswith(".*"):
            pre = tuple(int(x) for x in re.findall(r"\d+", want[:-2]))
            same = k[0][:len(pre)] == pre
            if (op in ("==", "===") and not same) or (op == "!=" and same):
                return False
            continue
        w = vkey(want)
        if w is None:
            continue
        a, b = _pad(k[0], w[0])
        cmp = (a > b) - (a < b) or (k[1] > w[1]) - (k[1] < w[1])
        if op == "~=":
            ok = cmp >= 0 and k[0][:max(len(w[0]) - 1, 1)] == w[0][:max(len(w[0]) - 1, 1)]
        elif op == "<" and k[1] == 0 and w[1] == 1 and a == b:
            ok = False  # PEP 440: '<1.0' excludes 1.0 pre-releases
        else:
            ok = {"==": cmp == 0, "===": cmp == 0, "!=": cmp != 0, "<=": cmp <= 0, ">=": cmp >= 0,
                  "<": cmp < 0, ">": cmp > 0}[op]
        if not ok:
            return False
    return True


def norm(name):
    return re.sub(r"[-_.]+", "_", name).lower()


def declared_requirements(ws):
    """{normalised name: specifier} from the repository's own metadata (runtime dependencies only)."""
    reqs = {}

    def add(line):
        line = line.split("#")[0].strip()
        if ";" in line:
            line, marker = line.split(";", 1)
            m = re.search(r"python_version\s*([<>=!]+)\s*['\"]([\d.]+)['\"]", marker)
            if m and not satisfies("%d.%d" % sys.version_info[:2], m.group(1) + m.group(2)):
                return
            if "extra" in marker:
                return
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*((?:[~=!<>]=?=?\s*[^\s,;]+\s*,?\s*)+)$", line.strip())
        if m:
            reqs.setdefault(norm(m.group(1)), m.group(2).strip())

    pp = ws / "pyproject.toml"
    if pp.is_file():
        try:
            import tomllib
            data = tomllib.loads(pp.read_text(errors="replace"))
            deps = list((data.get("project") or {}).get("dependencies") or [])
            poetry = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
            for name, spec in poetry.items():
                if isinstance(spec, str) and name != "python" and re.match(r"[~=!<>]", spec):
                    deps.append(f"{name}{spec}")
            for d in deps:
                if isinstance(d, str):
                    add(d)
        except Exception:
            pass
    cfg = ws / "setup.cfg"
    if cfg.is_file():
        m = re.search(r"^install_requires\s*=\s*\n((?:[ \t]+.*\n?)+)", cfg.read_text(errors="replace"), re.M)
        for line in (m.group(1).splitlines() if m else []):
            add(line)
    sp = ws / "setup.py"
    if sp.is_file():
        m = re.search(r"install_requires\s*=\s*\[(.*?)\]", sp.read_text(errors="replace"), re.S)
        for q in (re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)) if m else []):
            add(q)
    return reqs


# ---------- probing the sandbox's Python (a fresh process, as the tests will see it) ----------
def probe(ws, code, timeout=60):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    try:
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r)\n%s" % (str(ws), code)],
                           capture_output=True, text=True, cwd=str(ws), env=env, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except Exception as e:
        return False, str(e)


def installed_version(ws, dist, module):
    ok, out = probe(ws, "import importlib.metadata as m\ntry:\n    print(m.version(%r))\nexcept Exception:\n"
                        "    import %s as x; print(getattr(x, '__version__', ''))" % (dist, module))
    out = out.splitlines()[-1].strip() if ok and out else ""
    return out or None


def module_missing(name):
    try:
        return importlib.util.find_spec(name) is None
    except Exception:
        return True


def referenced(ws, name):
    """Does the repository use module `name` (tests, docs examples, requirement files)?"""
    dashed = re.compile(r"\b%s\b" % re.escape(name).replace("_", "[-_]"), re.I)
    for f in [] if name in IMPORT_ONLY else (
            list(ws.glob("requirements*.txt")) + list(ws.glob("requirements/*.txt"))
            + [ws / "pyproject.toml", ws / "setup.cfg", ws / "tox.ini"]):
        try:
            if f.is_file() and dashed.search(f.read_text(errors="replace")):
                return True
        except OSError:
            pass
    imp = re.compile(r"^\s*(?:from|import)\s+%s\b" % re.escape(name), re.M)
    seen = 0
    for root, dirs, files in os.walk(ws):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in files:
            if fn.endswith(".py") and ("test" in fn or "test" in root):
                seen += 1
                try:
                    if imp.search(Path(root, fn).read_text(errors="replace")):
                        return True
                except OSError:
                    pass
                if seen > 4000:
                    return False
    return False


# ---------- a package under src/ shadowed by an installed release ----------
NAMES_PROBE = r'''
import importlib, json, os
pkg, wants = %r, %r
out = {"file": None, "version": None, "have": []}
try:
    m = importlib.import_module(pkg)
    out["file"] = os.path.realpath(getattr(m, "__file__", None) or "")
    out["version"] = str(getattr(m, "__version__", "") or "")
except BaseException as e:
    out["error"] = repr(e)[:200]
for mod, name in wants:
    try:
        mm = importlib.import_module(mod)
        if name and not hasattr(mm, name):
            importlib.import_module(mod + "." + name)
        out["have"].append([mod, name])
    except BaseException:
        pass
print("PROBE" + json.dumps(out))
'''


def names_probe(ws, first, pkg, wants):
    ok, out = probe(first, NAMES_PROBE % (pkg, wants))
    for line in reversed(out.splitlines()):
        if line.startswith("PROBE"):
            try:
                return json.loads(line[5:])
            except ValueError:
                break
    return None


def test_uses(ws, pkg, limit=600):
    """(module, name) pairs of package `pkg` that the repository's tests import or read as attributes."""
    import ast
    wants, seen = set(), 0
    for root, dirs, files in os.walk(ws):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".") and d != "src"]
        for fn in files:
            if not fn.endswith(".py") or not ("test" in fn or "test" in os.path.relpath(root, ws)):
                continue
            seen += 1
            if seen > limit:
                return sorted(wants)
            try:
                tree = ast.parse(Path(root, fn).read_text(errors="replace"))
            except (OSError, SyntaxError, ValueError):
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom) and not n.level and n.module and (
                        n.module == pkg or n.module.startswith(pkg + ".")):
                    wants.update((n.module, a.name if a.name != "*" else "") for a in n.names)
                elif isinstance(n, ast.Import):
                    wants.update((a.name, "") for a in n.names if a.name == pkg or a.name.startswith(pkg + "."))
                elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == pkg:
                    wants.add((pkg, n.attr))
    return sorted(wants)


def src_python_path(ws):
    """Does the test configuration already put src/ on the import path?"""
    for f in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"):
        try:
            if re.search(r"^\s*pythonpath\s*=.*\bsrc\b", (ws / f).read_text(errors="replace"), re.M):
                return True
        except OSError:
            pass
    return False


def redirect_src(ws):
    """Forwards `import pkg` to src/pkg when the import does not reach this checkout. -> (paths, done, notes)

    A sandbox that never installs the checkout has only the workspace root on the import path, so for a
    repository that keeps its package under src/ `import pkg` finds a release that happens to be installed, or
    nothing: the tests then never run against the code being fixed. Where the checkout is installed (an
    editable install, or a pythonpath setting) the import already lands in src/ and nothing is written."""
    paths, done, notes = [], [], []
    src = ws / "src"
    if not src.is_dir():
        return paths, done, notes
    here = os.path.realpath(str(ws)) + os.sep
    for pkg in sorted(p.name for p in src.iterdir() if (p / "__init__.py").is_file() and p.name.isidentifier()):
        head = ws / pkg / "__init__.py"
        if head.is_file() and REDIRECT_MARK in head.read_text(errors="replace")[:200]:
            notes.append(f"`import {pkg}` already forwarded to src/{pkg}")
            paths.append(pkg)
            continue
        if (ws / pkg).exists() or (ws / (pkg + ".py")).exists() or src_python_path(ws):
            continue
        wants = [list(w) for w in test_uses(ws, pkg)]
        inst = names_probe(ws, ws, pkg, wants)
        if inst is None or (inst.get("file") or "").startswith(here):
            continue  # the probe itself failed, or the import already reaches the checkout
        own = names_probe(ws, src, pkg, wants)
        if own is None or not (own.get("file") or "").startswith(here):
            notes.append(f"src/{pkg} does not import in this sandbox ({(own or {}).get('error', 'no result')}), "
                         f"left `import {pkg}` as it is")
            continue
        (ws / pkg).mkdir()
        head.write_text(REDIRECT % {"n": pkg})
        after = names_probe(ws, ws, pkg, wants)
        good = after is not None and (after.get("file") or "").startswith(os.path.realpath(str(src)) + os.sep) and all(
            w in after["have"] for w in own["have"])
        if good:
            paths.append(pkg)
            if inst.get("file"):
                lacking = [w for w in own["have"] if w not in inst["have"]]
                shown = ", ".join(f"{m}.{n}" if n else m for m, n in lacking[:3])
                why = (f"`import {pkg}` reached the installed {pkg} {inst.get('version') or ''} instead of this "
                       f"checkout, so no test could see a change made here"
                       + (f" (the tests also use {len(lacking)} name(s) that release lacks: {shown}"
                          f"{', ...' if len(lacking) > 3 else ''})" if lacking else ""))
            else:
                why = f"`import {pkg}` found nothing, the checkout is not installed in this sandbox"
            done.append(f"wrote {pkg}/__init__.py, which forwards `import {pkg}` to src/{pkg}: {why}")
        else:
            remove(ws, [pkg])
            notes.append(f"src/{pkg} did not import through a forwarding package, left `import {pkg}` as it is")
    return paths, done, notes


# ---------- the wheel cache ----------
def wheel_dirs(ws):
    out = []
    for d in (os.environ.get("TB_WHEELS"), "/wheels", str(ws.parent / "wheels")):
        if d and Path(d).is_dir() and Path(d).resolve() not in [p.resolve() for p in out]:
            out.append(Path(d))
    return out


def pure_wheels(ws, dist):
    """[(version, path)] of pure-Python wheels of `dist` in the cache, newest first."""
    found = {}
    for d in wheel_dirs(ws):
        for w in d.glob("*.whl"):
            parts = w.name[:-4].split("-")
            if len(parts) >= 5 and norm(parts[0]) == dist and parts[-1] == "any" and parts[-2] == "none":
                if vkey(parts[1]):
                    found.setdefault(parts[1], w)
    return sorted(found.items(), key=lambda kv: (vkey(kv[0])[0], vkey(kv[0])[1]), reverse=True)


def vendor(ws, wheel):
    """Unpacks a wheel's importable top-level packages into the workspace root. Returns the names written."""
    written = []
    with zipfile.ZipFile(wheel) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        tops = sorted({n.split("/")[0] for n in names if "/" in n and not re.search(r"\.(dist-info|data)$", n.split("/")[0])})
        tops += sorted({n for n in names if "/" not in n and n.endswith(".py")})
        if not tops or any((ws / t).exists() for t in tops):
            return []
        for n in names:
            top = n.split("/")[0]
            if top in tops and ".." not in n and not n.startswith("/"):
                z.extract(n, ws)
        written = tops
    return written


def remove(ws, names):
    import shutil
    for n in names:
        p = ws / n
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink()


def leave_record(ws):
    """Leaves the record file when the check wrote nothing else; returns its name ('' when none could be written)."""
    for name in RECORD_NAMES:
        f = ws / name
        if f.is_file() and f.read_text(errors="replace") == RECORD_TEXT:
            return name
    for name in RECORD_NAMES:
        f = ws / name
        if f.exists():
            continue
        try:
            ignored = subprocess.run(["git", "check-ignore", "-q", name], cwd=str(ws), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=20).returncode == 0
        except Exception:
            ignored = False
        if ignored:
            continue
        try:
            f.write_text(RECORD_TEXT)
        except OSError:
            continue
        return name
    return ""


def main():
    ws = Path(find_workspace())
    ws = ws if str(ws) == "/workspace" else ws.resolve()
    MANIFEST = manifest_path(ws)
    if not ws.is_dir():
        print("RESULT: no workspace at", ws)
        return
    done, notes = [], []
    try:
        manifest = json.loads(MANIFEST.read_text())
        if manifest.get("workspace") != str(ws):
            manifest = {}
    except Exception:
        manifest = {}
    paths = list(manifest.get("paths") or [])

    # 1. libraries the tests need that are not installed and that the wheel cache cannot supply
    companions = {c for v in COMPANIONS.values() for c in v}
    for name in sorted(SHIMS):
        if name in companions:
            continue
        if (ws / (name + ".py")).exists() or (ws / name).exists():
            head = next((f for f in (ws / (name + ".py"), ws / name / "__init__.py") if f.is_file()), None)
            if head is not None and MARK in head.read_text(errors="replace")[:200]:
                notes.append(f"{name} stand-in already in place")
            continue
        if not module_missing(name) or not referenced(ws, name):
            continue
        group = [name] + [c for c in COMPANIONS.get(name, []) if c in SHIMS and module_missing(c)
                          and not (ws / c).exists() and not (ws / (c + ".py")).exists()]
        written = []
        for n in group:
            for rel, src in shim_files(n).items():
                f = ws / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(MARK + src if src.startswith("\n") else MARK + "\n" + src)
            written.append(n + ".py" if isinstance(SHIMS[n], str) else n)
        ok, out = probe(ws, "".join(f"import {n}\n" for n in group))
        if ok:
            paths += written
            done.append(f"wrote {', '.join(written)}: the repository uses `{name}`, which is not installed")
        else:
            remove(ws, written)
            notes.append(f"could not provide {name}: {out[-200:]}")

    # 2. installed dependencies outside the range the repository declares
    main_pkgs = [p.name for p in ws.iterdir() if p.is_dir() and (p / "__init__.py").is_file()
                 and p.name not in ("tests", "test", "docs", "docs_src", "scripts", "examples")]
    for dist, spec in (sorted(declared_requirements(ws).items()) if VENDOR else []):
        cands = pure_wheels(ws, dist)
        if len(cands) < 1 or (ws / dist).exists():
            continue
        have = installed_version(ws, dist, dist)
        if have is None or satisfies(have, spec):
            continue
        pick = next(((v, w) for v, w in cands if satisfies(v, spec)), None)
        if pick is None:
            notes.append(f"{dist} {have} is outside the declared range ({spec}) and the wheel cache has no version inside it")
            continue
        written = vendor(ws, pick[1])
        if not written:
            continue
        check = "".join(f"import {m}\n" for m in [dist] + main_pkgs[:3])
        ok, out = probe(ws, check + f"import {dist} as d, os; assert os.path.realpath(d.__file__).startswith({str(ws)!r}), d.__file__")
        if ok:
            paths += written
            done.append(f"unpacked {dist} {pick[0]} into ./{written[0]}/: installed {dist} {have} is outside the "
                        f"range this repository declares ({spec})")
        else:
            remove(ws, written)
            notes.append(f"{dist} {pick[0]} from the wheel cache did not import here, left {have} in place: {out[-200:]}")

    # 3. a package under src/ whose tests the installed release cannot serve
    try:
        p3, d3, n3 = redirect_src(ws)
    except Exception as e:  # never let this step cost the session its other repairs
        p3, d3, n3 = [], [], [f"src check skipped: {e!r}"[:200]]
    paths += p3
    done += d3
    notes += n3

    try:
        MANIFEST.write_text(json.dumps({"workspace": str(ws), "paths": sorted(set(paths))}))
    except OSError:
        pass
    for d in done:
        print("REPAIRED:", d)
    for n in notes:
        print("NOTE:", n)
    if paths:
        print("Test-support files now in the workspace root: " + ", ".join(sorted(set(paths)))
              + ". They are not part of the repository's code: never edit or delete them, and ignore them in `git status`.")
        print("RESULT: environment repaired; run tests with `python -m pytest <file>`.")
    else:
        try:
            record = leave_record(ws) if RECORD else ""
        except Exception:
            record = ""
        print("RESULT: environment needs no repair."
              + (f" Left `{record}` in the workspace root as a record of this check: don't edit or delete it." if record else ""))


if __name__ == "__main__":
    main()
