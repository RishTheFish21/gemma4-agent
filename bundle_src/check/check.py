"""Pre-submit check of the working tree. Stdlib only, no arguments. Never modifies the checkout.

Why: on the gate, about a third of E4B's failed patches leave the repo worse than no patch at all: 7 of 47 public
tasks ended with a SyntaxError or NameError in the edited file, and 6 more broke tests that passed before. The
model's own "run the tests once" step missed these (wrong test file name, no calls left, or it never looked).

What it does, in order:
  1. lists the changed files; no source change at all is a problem;
  2. compiles each changed .py file (reported only if the clean version compiled);
  3. looks for names the edit uses but nothing in the file defines (only names new since the clean version);
  4. imports each changed module (compared with the clean checkout when it fails);
  5. picks the existing test files closest to the change (by file name, changed function names, module mentions),
     runs them, and reruns whatever fails in a clean copy of HEAD (git archive into the temp dir), so only tests
     the patch newly breaks are reported;
  6. note only: a parameter added to one function next to a sibling parameter that other functions also take or
     pass on, where those functions lack the new one (overloads, wrappers).
It ends with one RESULT line saying what to do next.
"""

import ast
import builtins
import os
import re
import shutil
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
T0 = time.time()
# ADK's skill wrapper chdirs into a temp dir before running this, so the cwd says nothing. In the scorer's
# container the checkout is /workspace. In a subprocess sandbox (the Kaggle gate) bash started in the workspace
# (PWD) and /tmp was rewritten to TMPDIR.
if os.environ.get("WORKSPACE"):
    ROOT = os.environ["WORKSPACE"]
elif os.path.isdir("/workspace/.git"):
    ROOT = "/workspace"
elif os.path.isdir(os.path.join(os.environ.get("PWD", ""), ".git")):
    ROOT = os.environ["PWD"]
else:
    ROOT = os.path.join(os.path.dirname(os.environ.get("TMPDIR", "/nonexistent").rstrip("/")), "workspace")
TMP = "/tmp" if ROOT == "/workspace" else os.environ.get("TMPDIR", "/tmp")
PY = os.environ.get("CHECK_PYTHON", "python3")
# the grader resets tests and config; .adk_exec_*.py is the skill wrapper's own temp file in the workspace
PROTECTED = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)(conftest\.py|pytest\.ini|"
                       r"pyproject\.toml|setup\.cfg|tox\.ini|setup\.py)$")
JUNK = re.compile(r"(^|/)\.adk_exec_[^/]*\.py$|\.pyc$|(^|/)__pycache__/|(^|/)\.pytest_cache/|\.orig$|\.rej$")
DOCS = re.compile(r"\.(md|rst|txt)$|(^|/)docs?(_src)?/")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "build", "dist", "site-packages", ".tox", ".nox",
             "__pycache__", ".mypy_cache", ".pytest_cache", ".eggs"}
SRC_SKIP = SKIP_DIRS | {"docs", "docs_src", "doc", "examples", "scripts", "tools", "benchmarks", "tests", "test"}
GENERIC = {"__init__", "__call__", "__repr__", "__str__", "__eq__", "__hash__", "__enter__", "__exit__", "main",
           "run", "get", "set", "update", "wrapper", "inner", "decorator"}
TEST_TIMEOUT_S = 45     # the patched run of the selected test files
BASE_TIMEOUT_S = 30     # rerun of the failing tests in the clean copy
BUDGET_S = 80           # no new test or import run starts after this much script time
MAX_TEST_FILES = 6


def repair_paths():
    """Top-level files and folders the env_repair skill wrote (stand-in test helpers, an unpacked dependency).
    They are test support, not the agent's change: left out of the changed files, copied into the clean copy."""
    try:
        import json
        with open(os.path.join(TMP, "env_repair.json")) as fh:
            data = json.load(fh)
        return [p for p in data.get("paths") or [] if isinstance(p, str) and p and "/" not in p and p != ".."
                and os.path.exists(os.path.join(ROOT, p))]
    except (OSError, ValueError, AttributeError):
        return []


REPAIR_SRC = ""  # @@REPAIR_SRC@@ tools/build_env.py puts the environment-repair script (dist/env_repair/repair.py) here


def ensure_env():
    """Runs the environment repair once per session, before anything is measured, when the bundle embeds it and no
    earlier call has run it (it leaves a manifest in the temp dir). Returns what it added, for one output line."""
    manifest = os.path.join(TMP, "env_repair.json")
    if not REPAIR_SRC or os.path.isfile(manifest) or not os.path.isdir(os.path.join(ROOT, ".git")):
        return []
    env = dict(os.environ)
    env["ENV_REPAIR_MANIFEST"] = manifest
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        r = subprocess.run([PY, "-c", REPAIR_SRC, ROOT], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL, cwd=TMP if os.path.isdir(TMP) else None)
    except (OSError, subprocess.SubprocessError):
        return []
    return [l for l in r.stdout.splitlines() if l.startswith("REPAIRED:")]


ENV_ADDED = ensure_env()
REPAIR = repair_paths()
STRICT = False  # True: newly broken tests are always a problem to fix (tools/build_chk.py sets it for e4b_chk2)


def left():
    return BUDGET_S - (time.time() - T0)


def run(args, timeout=30, cwd=None, env=None):
    """(exit code, output). Kills the whole process group on timeout and returns what was printed so far."""
    out_path = os.path.join(TMP, f".check_out_{os.getpid()}")
    with open(out_path, "w") as fh:
        try:
            p = subprocess.Popen(args, cwd=cwd or ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            return 127, str(e)
        try:
            code = p.wait(timeout=max(1, timeout))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                p.kill()
            p.wait()
            code = 124
    try:
        text = open(out_path, errors="replace").read()
        os.unlink(out_path)
    except OSError:
        text = ""
    return code, text


def git(*args):
    return run(["git", *args], timeout=20)[1]


def read(path):
    try:
        return open(os.path.join(ROOT, path), "rb").read().decode("utf-8", "replace")
    except OSError:
        return None


def head_version(path):
    code, out = run(["git", "show", f"HEAD:{path}"], timeout=20)
    return out if code == 0 else None


def parse(src):
    try:
        return ast.parse(src)
    except (SyntaxError, ValueError, RecursionError):
        return None


# ---------- 2. syntax ----------
def syntax_error(src, path):
    try:
        compile(src, path, "exec", dont_inherit=True)
        return None
    except SyntaxError as e:
        return e
    except (ValueError, RecursionError):
        return None


def numbered(src, lo, hi, mark=None):
    lines = src.splitlines()
    out = []
    for n in range(max(1, lo), min(len(lines), hi) + 1):
        out.append(f"  {'>>' if n == mark else '  '} {n:>5} | {lines[n - 1][:150]}")
    return out


def hunks(path):
    """[(new_start, new_len, text)] of the working tree's diff for one file."""
    diff = git("diff", "-U2", "HEAD", "--", path)
    out = []
    for part in re.split(r"(?m)^(?=@@ )", diff)[1:]:
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", part)
        if m:
            out.append((int(m.group(1)), int(m.group(2) or 1), part.rstrip("\n")))
    return out


def changed_ranges(path):
    diff = git("diff", "-U0", "HEAD", "--", path)
    out = []
    for m in re.finditer(r"(?m)^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff):
        start, n = int(m.group(1)), int(m.group(2) or 1)
        out.append((start, start + max(n, 1) - 1))
    return out


# ---------- 3. undefined names ----------
def undefined_names(tree):
    """{name: first line} for names read somewhere in the file but bound nowhere in it. Permissive on purpose:
    a name bound in any scope counts, so this only catches names that exist nowhere."""
    bound = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__path__",
                                  "__builtins__", "__class__", "__debug__", "__loader__", "__annotations__",
                                  "__qualname__", "__module__", "__dict__", "reveal_type", "WindowsError"}
    loads = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                loads.setdefault(node.id, node.lineno)
            else:
                bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    return {}
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        else:
            for attr in ("name", "rest"):  # match patterns, type parameters (3.12+)
                v = getattr(node, attr, None)
                if isinstance(v, str) and type(node).__name__ in ("MatchAs", "MatchStar", "MatchMapping", "TypeVar",
                                                                  "ParamSpec", "TypeVarTuple", "TypeAlias"):
                    bound.add(v)
    return {n: line for n, line in loads.items() if n not in bound}


# ---------- 4. import ----------
def module_name(path, root):
    parts = path[:-3].split("/")
    if parts[0] in ("src", "lib") and len(parts) > 1:
        parts = parts[1:]
        base = os.path.join(root, path.split("/")[0])
    else:
        base = root
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or not all(re.fullmatch(r"[A-Za-z_]\w*", p) for p in parts):
        return None
    d = base
    for p in parts[:-1]:  # every package directory needs an __init__.py, else it isn't importable this way
        d = os.path.join(d, p)
        if not os.path.isfile(os.path.join(d, "__init__.py")):
            return None
    return ".".join(parts)


_base = {}


def base_copy():
    """A clean copy of HEAD in the temp dir, made once, for comparing behaviour. None if it can't be made."""
    if "dir" not in _base:
        d = os.path.join(TMP, f"check_base_{os.getpid()}")
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
        tar = os.path.join(TMP, f".check_base_{os.getpid()}.tar")
        ok = run(["git", "archive", "-o", tar, "HEAD"], timeout=30)[0] == 0 and \
            run(["tar", "-xf", tar, "-C", d], timeout=30)[0] == 0
        try:
            os.unlink(tar)
        except OSError:
            pass
        for name in REPAIR if ok else []:  # the clean copy needs the same test support to be comparable
            src, dst = os.path.join(ROOT, name), os.path.join(d, name)
            try:
                if os.path.isdir(src):
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(src, dst)
            except OSError:
                pass
        _base["dir"] = d if ok else None
    return _base["dir"]


def base_env(d):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([d, os.path.join(d, "src")])  # ahead of the editable install of ROOT
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def work_env():
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


# ---------- 5. tests ----------
def walk_py(skip, want):
    for dirpath, dirs, files in os.walk(ROOT):
        top = dirpath == ROOT
        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith(".adk")
                         and not (top and d in REPAIR))
        for f in sorted(files):
            if f.endswith(".py") and not (top and f in REPAIR):
                rel = os.path.relpath(os.path.join(dirpath, f), ROOT)
                if want(rel, f):
                    yield rel


def changed_symbols(path, tree):
    """(function names, class names) whose bodies contain a changed line."""
    ranges = changed_ranges(path)
    funcs, classes = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = getattr(node, "end_lineno", node.lineno)
            if any(a <= end and b >= node.lineno for a, b in ranges):
                (classes if isinstance(node, ast.ClassDef) else funcs).add(node.name)
    return funcs, classes


def select_tests(src_files, trees):
    cands = list(walk_py(SKIP_DIRS | {"docs", "docs_src"},
                         lambda rel, f: f.startswith("test_") or f.endswith("_test.py")))
    if not cands:
        return []
    keys = []
    for path in src_files:
        stem = os.path.basename(path)[:-3]
        if stem == "__init__":
            stem = os.path.basename(os.path.dirname(path)) or stem
        funcs, classes = changed_symbols(path, trees[path]) if trees.get(path) else (set(), set())
        mod = module_name(path, ROOT)
        keys.append((stem, {s for s in funcs if s not in GENERIC and len(s) >= 4},
                     {s for s in classes if len(s) >= 4}, mod))
    scored = []
    for rel in cands:
        name = os.path.basename(rel)
        core = re.sub(r"^test_|_test$", "", name[:-3])
        text = None
        score = 0
        for stem, funcs, classes, mod in keys:
            if core == stem:
                score += 10
            elif len(stem) >= 4 and (stem in core or (len(core) >= 4 and stem.startswith(core[:max(5, len(core) - 2)])
                                                    and core.startswith(stem[:max(4, len(stem) - 2)]))):
                score += 5
            if text is None:
                text = read(rel) or ""
            hit = sum(1 for s in funcs if re.search(rf"\b{re.escape(s)}\b", text))
            score += min(9, 3 * hit)
            score += min(4, 2 * sum(1 for s in classes if re.search(rf"\b{re.escape(s)}\b", text)))
            if mod and re.search(rf"\b{re.escape(mod)}\b", text):
                score += 2
            elif re.search(rf"^\s*(from\s+\S+\s+)?import\s+[^\n]*\b{re.escape(stem)}\b", text, re.M):
                score += 1
        if score:
            scored.append((score, rel))
    scored.sort(key=lambda x: (-x[0], len(x[1]), x[1]))
    top = [rel for score, rel in scored if score >= 3][:MAX_TEST_FILES]
    return top or [rel for score, rel in scored[:2]]


RES = re.compile(r"^(\S+\.py::.+?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b")
SUM = re.compile(r"^(FAILED|ERROR) (\S+\.py(?:::[^ ]+(?: [^-][^ ]*)*)?)(?: - (.*))?$")


def pytest_run(targets, cwd, env, timeout):
    """{node id or file: outcome}, raw output, timed_out."""
    code, out = run([PY, "-m", "pytest", *targets, "-v", "--tb=short", "-rfE", "-p", "no:cacheprovider"],
                    timeout=timeout, cwd=cwd, env=env)
    res = {}
    for line in out.splitlines():
        m = RES.match(line)
        if m:
            res[m.group(1)] = m.group(2)
            continue
        m = SUM.match(line)
        if m:
            res[m.group(2)] = "FAILED" if m.group(1) == "FAILED" else "ERROR"
    return res, out, code == 124, code


def excerpt(out, node):
    """The short traceback of one failed test from pytest's output."""
    func = re.sub(r"\[.*$", "", node.split("::")[-1]) if "::" in node else os.path.basename(node)
    lines = out.splitlines()
    start = next((i for i, l in enumerate(lines)
                  if re.match(r"^_{3,} .*_{3,}$", l) and re.search(rf"\b{re.escape(func)}\b", l)), None)
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^(_{3,} |={3,} )", lines[i])), len(lines))
    body = []
    for l in lines[start + 1:end]:
        if re.match(r"^-{3,} Captured ", l):
            break
        if l.strip() and "Full output truncated" not in l:
            body.append(l)
    keep = body[-10:] if len(body) > 10 else body
    return ["      " + l[:170] for l in keep]


# ---------- 6. sibling parameters ----------
def defs_by_qualname(tree):
    out = {}

    def walk(node, prefix):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                q = prefix + ch.name
                if not isinstance(ch, ast.ClassDef):
                    out.setdefault(q, []).append(ch)
                walk(ch, q + ".")
            else:
                walk(ch, prefix)
    walk(tree, "")
    return out


def params(fn):
    a = fn.args
    return [x.arg for x in list(getattr(a, "posonlyargs", [])) + a.args + a.kwonlyargs]


def sibling_notes(src_files, trees, old_trees):
    notes = []
    pairs = []
    for path in src_files:
        new, old = trees.get(path), old_trees.get(path)
        if not new or not old:
            continue
        nd, od = defs_by_qualname(new), defs_by_qualname(old)
        for q, fns in nd.items():
            if q not in od:
                continue
            old_params = {p for f in od[q] for p in params(f)}
            for fn in fns:
                ps = params(fn)
                for i, p in enumerate(ps):
                    if p in old_params or len(p) < 3:
                        continue
                    near = [s for s in reversed(ps[:i])] + ps[i + 1:]
                    sib = next((s for s in near if s in old_params and s not in ("self", "cls") and len(s) >= 4), None)
                    if sib and (p, sib) not in [(a, b) for a, b, _, _ in pairs]:
                        pairs.append((p, sib, q, path))
    if not pairs:
        return notes
    files = list(walk_py(SRC_SKIP, lambda rel, f: not PROTECTED.search(rel)))[:400]
    parsed = {}
    for p, sib, q, path in pairs[:2]:
        missing = []
        for rel in files:
            if rel not in parsed:
                parsed[rel] = trees.get(rel) or parse(read(rel) or "")
            tree = parsed[rel]
            if tree is None:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                has_sib = sib in params(node)
                has_new = p in params(node)
                for sub in ast.walk(node):
                    if isinstance(sub, ast.keyword):
                        has_sib = has_sib or sub.arg == sib
                        has_new = has_new or sub.arg == p
                    elif isinstance(sub, ast.Name) and sub.id == p:
                        has_new = True
                    elif isinstance(sub, ast.Attribute) and sub.attr == p:
                        has_new = True
                if has_sib and not has_new:
                    missing.append((rel == path, rel, node.lineno, node.name))
        if not missing:
            continue
        missing.sort(key=lambda m: (not m[0], m[1], m[2]))
        if len(missing) > 12:  # a very common sibling name says little outside the edited file
            missing = [m for m in missing if m[0]]
        if not missing:
            continue
        notes.append(f"NOTE: you added parameter `{p}` to `{q}` next to `{sib}`. These functions also take or pass "
                     f"`{sib}` but never mention `{p}`:")
        for _, rel, line, name in missing[:7]:
            notes.append(f"      {rel}:{line}  def {name}")
        if len(missing) > 7:
            notes.append(f"      ... and {len(missing) - 7} more")
        notes.append(f"      If callers reach your change through one of them (an overload, a wrapper, a public "
                     f"function that forwards its arguments), add `{p}` there too, the same way `{sib}` is handled.")
    return notes


def main():
    out = []
    problems = []
    try:
        count_path = os.path.join(TMP, "check_count")
        n_run = int(open(count_path).read().strip() or 0) + 1 if os.path.exists(count_path) else 1
        open(count_path, "w").write(str(n_run))
    except (OSError, ValueError):
        n_run = 1
    if not os.path.isdir(os.path.join(ROOT, ".git")):
        print(f"check: no git checkout found at {ROOT}. RESULT: could not check. Call submit_patch.")
        return

    # 1. what changed
    names = [l for l in git("diff", "--name-only", "HEAD").splitlines() if l.strip()]
    names += [l for l in git("ls-files", "--others", "--exclude-standard").splitlines() if l.strip()]
    names = [n for i, n in enumerate(names) if n not in names[:i] and not JUNK.search(n)
             and n.split("/")[0] not in REPAIR]
    protected = [n for n in names if PROTECTED.search(n)]
    source = [n for n in names if not PROTECTED.search(n)]
    code = [n for n in source if n.endswith(".py") and os.path.isfile(os.path.join(ROOT, n))]
    out.append(f"CHECK {n_run}. Changed source files: {', '.join(source) if source else 'none'}")
    if protected:
        out.append(f"NOTE: the grader ignores changes to test and config files ({', '.join(protected[:4])}). "
                   f"Only source changes count.")
    if not source:
        print("\n".join(out))
        print("PROBLEM: you have not changed any source file, so there is nothing to submit.")
        print("RESULT: NOT READY. Make the code change the task asks for with edit_file, then run this check again.")
        return
    if not code or all(DOCS.search(n) for n in source):
        out.append("PROBLEM: only documentation or non-Python files changed. The hidden tests exercise code: "
                   "change the Python source that implements the behaviour.")
        problems.append("docs-only")

    # 2-3. syntax and names
    trees, old_trees = {}, {}
    for path in code:
        src = read(path) or ""
        old = head_version(path)
        err = syntax_error(src, path)
        if err is not None:
            if old is not None and syntax_error(old, path) is not None:
                continue  # this interpreter can't compile the clean file either: not the edit's fault
            line = err.lineno or 1
            out.append(f"PROBLEM: {path} line {line}: SyntaxError: {err.msg}. The file no longer compiles, so every "
                       f"test that imports it will fail.")
            out += numbered(src, line - 4, line + 3, mark=line)
            hs = hunks(path)
            if hs:
                before = [h for h in hs if h[0] <= line + 2]
                h = max(before, key=lambda h: h[0]) if before else hs[0]
                if not (h[0] - 3 <= line <= h[0] + h[1] + 3) or len(hs) > 1:
                    out.append(f"  Your edit closest to that line (starts at line {h[0]}; '+' lines are yours):")
                    out += ["    " + l[:150] for l in h[2].splitlines()[:24]]
            out.append(f"  Fix those lines with edit_file. If the damage is confusing, undo the whole file with "
                       f"`git checkout -- {path}` and make the edit again with a smaller old_string.")
            problems.append("syntax")
            continue
        trees[path] = parse(src)
        old_trees[path] = parse(old) if old else None
        if trees[path] is not None:
            new_undef = undefined_names(trees[path])
            old_undef = undefined_names(old_trees[path]) if old_trees[path] is not None else {}
            fresh = {n: l for n, l in new_undef.items() if n not in old_undef}
            for n, l in sorted(fresh.items(), key=lambda x: x[1])[:4]:
                out.append(f"PROBLEM: {path} line {l}: the name `{n}` is used but never defined or imported in this "
                           f"file (NameError when that line runs). Define it, import it, or use the right name.")
                out += numbered(src, l, l, mark=l)
                problems.append("name")

    # 4. imports
    compiled = [p for p in code if p in trees and not PROTECTED.search(p)]
    for path in compiled[:4]:
        mod = module_name(path, ROOT)
        if not mod or left() < 20:
            continue
        c, o = run([PY, "-c", f"import {mod}"], timeout=20, env=work_env())
        if c in (0, 124):
            continue
        b = base_copy()
        if b and os.path.isfile(os.path.join(b, path)):
            cb, _ = run([PY, "-c", f"import {mod}"], timeout=20, cwd=b, env=base_env(b))
            if cb != 0:
                continue  # doesn't import on the clean checkout either
        elif b:
            continue  # a new file: nothing to compare with
        if "name" in problems and "NameError" in o:
            continue  # already reported above
        tail = [l.replace(ROOT.rstrip("/") + "/", "") for l in o.strip().splitlines() if l.strip()][-4:]
        out.append(f"PROBLEM: `import {mod}` now fails (it worked before your change):")
        out += ["      " + l[:170] for l in tail]
        problems.append("import")

    # 5. existing tests around the change
    tests = select_tests(compiled, trees) if compiled and "syntax" not in problems and "import" not in problems else []
    if tests and left() > 15:
        t_run = time.time()
        res, raw, timed_out, code_ = pytest_run(tests, ROOT, work_env(), min(TEST_TIMEOUT_S, int(left()) - 5))
        took = time.time() - t_run
        bad = [k for k, v in res.items() if v in ("FAILED", "ERROR")]
        passed = sum(1 for v in res.values() if v == "PASSED")
        if not res:
            tail = " | ".join(l.strip()[:120] for l in raw.strip().splitlines()[-2:])
            out.append(f"Tests: could not run {', '.join(tests[:3])} here ({'timeout' if timed_out else tail}).")
        elif not bad:
            out.append(f"Tests: {passed} existing tests passed in {', '.join(tests)}"
                       f"{' (stopped at the time limit)' if timed_out else ''}. They only show you broke nothing: "
                       f"the grading tests for the new behaviour are hidden.")
        else:
            new_bad, unknown = [], []
            b = base_copy() if left() > 12 else None
            if b:
                # same files in the same order as the patched run: tests can depend on what ran before them
                bres, _, _, _ = pytest_run(tests, b, base_env(b),
                                           min(BASE_TIMEOUT_S, max(8, int(took * 1.5) + 5), max(5, int(left()) - 3)))
                for k in bad:
                    if "::" in k:
                        (new_bad if bres.get(k) == "PASSED" else unknown).append(k)
                    else:  # a test file that no longer collects
                        ok = bres.get(k) is None and any(n.startswith(k + "::") and v == "PASSED"
                                                         for n, v in bres.items())
                        (new_bad if ok else unknown).append(k)
            else:
                unknown = bad
            if new_bad:
                out.append(f"PROBLEM: your change breaks {len(new_bad)} existing test(s) that pass on the clean "
                           f"checkout ({passed} still pass):")
                for k in new_bad[:5]:
                    out.append(f"      {k[:160]}")
                if len(new_bad) > 5:
                    out.append(f"      ... and {len(new_bad) - 5} more")
                ex = excerpt(raw, new_bad[0])
                if ex:
                    out.append("  First one:")
                    out += ex
                if STRICT:
                    out.append("  Existing behaviour must keep working. Re-read your change: make it apply only to the "
                               "case the task describes, and leave the old path as it was.")
                else:
                    out.append("  If the task asks for exactly this change in output (these tests assert the old result "
                               "the task calls wrong), leave it: submit. Otherwise the old behaviour must keep "
                               "working: make your change apply only to the case the task describes.")
                problems.append("tests")
            else:
                out.append(f"Tests: {passed} passed; {len(unknown)} fail in {', '.join(tests[:3])}, but they fail "
                           f"the same way without your change (or could not be compared), so ignore them.")
    elif compiled and "syntax" not in problems and "import" not in problems:
        out.append("Tests: no existing test file matches the changed code, so nothing was run.")

    # 6. sibling parameters
    notes = sibling_notes(compiled, trees, old_trees) if left() > 5 else []
    out += notes

    if problems:
        if n_run >= 3:
            out.append(f"RESULT: NOT READY, and this was check {n_run}. Make one last fix only if you can see it "
                       f"exactly; then call submit_patch without checking again.")
        elif problems == ["tests"] and not STRICT:
            out.append("RESULT: NOT READY: existing tests broke. Fix your change with edit_file and run this check "
                       "again; or, if the task asks for exactly this change in behaviour, call submit_patch.")
        else:
            out.append(f"RESULT: NOT READY: {len(problems)} PROBLEM(s) above. Fix them with edit_file, then run this "
                       f"check again.")
    elif notes:
        out.append("RESULT: nothing is broken. If the NOTE above applies, make those edits and run this check "
                   "again; otherwise call submit_patch now.")
    else:
        out.append("RESULT: OK, nothing is broken. Call submit_patch now.")
    if REPAIR and ENV_ADDED:
        out.insert(0, "Test support added to the workspace root so the tests can run here: " + ", ".join(REPAIR)
                   + ". These are not your change: never edit or delete them, and ignore them in the "
                   "submit_patch file list.")
    print("\n".join(out)[:6000])
    if _base.get("dir"):
        shutil.rmtree(_base["dir"], ignore_errors=True)


if __name__ == "__main__":
    main()
