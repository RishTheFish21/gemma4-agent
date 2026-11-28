#!/usr/bin/env python3
"""Lint of the source files changed in the task checkout. Stdlib only, no arguments, a second or two.

Run it after editing and before `submit_patch`. For every changed Python file outside the tests it checks that

1. the file compiles. An edit whose quotes arrived backslash-escaped (`\\"\\"\\"` where the file needs three plain
   quotes), or whose line breaks arrived as a literal backslash-n, is put right in place when that alone makes the
   file compile; any other syntax error is printed with the lines around it;
2. every name the edit uses is defined or imported in that file (compared with the file before the edit, so only
   names the edit introduced are reported), with the import the repository itself uses where one can be found.

It never touches the tests, the test configuration or the test-support files, and it changes a source file only
in case 1.
Usage: lint.py [workspace]   (default: the task checkout)
"""
import ast
import builtins
import json
import os
import re
import subprocess
import sys
import time
import typing
from pathlib import Path

MARK = "# env_repair stand-in"
REDIRECT_MARK = "# env_repair src redirect"
RECORD_NAMES = (".env_repair_checked", "env_repair_checked.txt", "ENV_REPAIR_CHECKED")
SUPPORT_TOP = {"inline_snapshot.py", "dirty_equals.py", "python_multipart", "multipart", "ujson.py", "orjson.py"}
TEST_DIRS = {"tests", "test", "testing"}
TRIPLE = re.compile(r"""(?:\\"){3}|(?:\\'){3}""")  # a triple quote with a backslash before each quote
T0 = time.time()
BUDGET = 25.0  # seconds for the whole script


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


def manifest_paths(ws):
    """Top-level names the environment repair wrote (its list is kept outside the workspace)."""
    if os.environ.get("ENV_REPAIR_MANIFEST"):
        f = Path(os.environ["ENV_REPAIR_MANIFEST"])
    else:
        tmp = "/tmp" if str(ws) == "/workspace" else os.environ.get("TMPDIR") or str(ws.parent / "tmp")
        f = Path(tmp if os.path.isdir(tmp) else "/tmp") / "env_repair.json"
    try:
        m = json.loads(f.read_text())
        if m.get("workspace") == str(ws):
            return {str(p).strip("/").split("/")[0] for p in m.get("paths") or []}
    except Exception:
        pass
    return set()


def git(ws, *args, timeout=20):
    try:
        r = subprocess.run(["git", *args], cwd=str(ws), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout)
        return r.returncode, r.stdout.decode("utf-8", "replace")
    except Exception:
        return 1, ""


def is_support(ws, rel, support):
    top = rel.split("/")[0]
    if top in support or top in SUPPORT_TOP or rel in RECORD_NAMES or top.endswith(".dist-info"):
        return True
    if rel.endswith(".py"):
        try:
            head = (ws / rel).read_text(errors="replace")[:200]
        except OSError:
            return False
        return MARK in head or REDIRECT_MARK in head
    return False


def is_test(rel):
    parts = rel.split("/")
    name = parts[-1]
    return (bool(set(parts[:-1]) & TEST_DIRS) or name.startswith("test_") or name.endswith("_test.py")
            or name in ("conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml"))


def parse_error(src):
    """None when src compiles, else (line, message)."""
    try:
        ast.parse(src)
        return None
    except SyntaxError as e:
        return (e.lineno or 0, e.msg or "invalid syntax")
    except (ValueError, RecursionError, MemoryError) as e:
        return (0, str(e)[:80])


def added_flags(ws, base, rel, n_lines, tracked):
    """One flag per line of the working file: True where the edit added or changed the line."""
    if not tracked:
        return [True] * n_lines
    rc, out = git(ws, "diff", "-U0", base, "--", rel)
    flags = [False] * n_lines
    for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", out, re.M):
        start, count = int(m.group(1)), int(m.group(2) or 1)
        for k in range(start, start + count):
            if 1 <= k <= n_lines:
                flags[k - 1] = True
    return flags


def candidates(lines, i):
    """Rewrites of line i (0-based) that undo an escaping accident: (what, replacement lines, lines consumed)."""
    old = lines[i]
    out = []
    unq = re.sub(r"\\([\"'])", r"\1", old)
    if unq != old:
        out.append(("removed the backslash before quotes", [unq], 1))
    if "\\n" in old:
        for text, what in ((old, "turned a literal \\n into a line break"),
                           (unq, "removed the backslash before quotes and turned a literal \\n into a line break")):
            parts = re.split(r"\\n", text)
            if len(parts) > 1 and all(p == "" or p[:1] in " \t" or k == 0 for k, p in enumerate(parts)):
                out.append((what, parts, 1))
    if i + 1 < len(lines):
        out.append(("joined a string that had been broken across two lines", [old + "\\n" + lines[i + 1]], 2))
    return out


def try_fix(src, flags):
    """Undo escaping accidents on edited lines, one at a time, each only if it moves the syntax error further down.
    Returns (new source, [(line, what)]) when the whole file then compiles, else (None, [])."""
    lines = src.split("\n")
    flags = list(flags) + [False] * (len(lines) - len(flags))
    fixes = []
    for _ in range(60):
        err = parse_error("\n".join(lines))
        if err is None:
            return "\n".join(lines), fixes
        ln = err[0]
        moved = False
        if 1 <= ln <= len(lines) and flags[ln - 1]:
            # a docstring whose opening and closing quotes both arrived escaped: undo the whole edited run at once
            lo = hi = ln - 1
            while lo > 0 and flags[lo - 1]:
                lo -= 1
            while hi + 1 < len(lines) and flags[hi + 1]:
                hi += 1
            block = [TRIPLE.sub(lambda m: m.group(0).replace("\\", ""), l) for l in lines[lo:hi + 1]]
            if block != lines[lo:hi + 1]:
                trial = lines[:lo] + block + lines[hi + 1:]
                e2 = parse_error("\n".join(trial))
                if e2 is None or e2[0] > ln:
                    fixes += [(k + 1, "removed the backslash before quotes") for k in range(lo, hi + 1)
                              if lines[k] != trial[k]]
                    lines = trial
                    continue
        # the reported line first, then edited lines nearby that hold an escape (the parser often reports a
        # broken line a few lines early or late)
        near = [i for i in sorted(range(ln - 4, ln + 8), key=lambda k: abs(k - (ln - 1)))
                if i not in (ln - 1, ln - 2, ln) and 0 <= i < len(lines) and ("\\n" in lines[i] or '\\"' in lines[i]
                                                                                 or "\\'" in lines[i])]
        for i in [ln - 1, ln - 2, ln] + near:
            if not (0 <= i < len(lines)) or not flags[i]:
                continue
            for what, new, used in candidates(lines, i):
                if used == 2 and (not flags[i + 1] or i in near):
                    continue
                trial = lines[:i] + new + lines[i + used:]
                e2 = parse_error("\n".join(trial))
                if e2 is None or e2[0] > ln + (len(new) - used if i < ln else 0):
                    lines = trial
                    flags = flags[:i] + [True] * len(new) + flags[i + used:]
                    fixes.append((i + 1, what))
                    moved = True
                    break
            if moved:
                break
        if not moved:
            return None, []
    return None, []


def undefined_names(tree):
    """{name: first line} for names read somewhere in the file but bound nowhere in it. Permissive on purpose:
    a name bound in any scope counts, so this only reports names that exist nowhere in the file."""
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


def module_of(rel):
    parts = rel[:-3].split("/")
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def library_files(ws, support):
    rc, out = git(ws, "ls-files", "*.py")
    files = []
    for rel in out.splitlines():
        top = rel.split("/")[0]
        if is_test(rel) or top in support or top in SUPPORT_TOP or top in ("docs", "docs_src", "examples", "scripts"):
            continue
        files.append(rel)
    return files[:1500]


COMMON = ("typing", "functools", "collections", "collections.abc", "itertools", "types", "dataclasses", "contextlib",
          "inspect", "warnings", "logging", "enum", "pathlib", "abc", "datetime", "copy", "operator", "asyncio", "re",
          "os", "sys", "json", "io", "time", "math", "threading", "textwrap", "decimal", "uuid", "weakref", "numbers",
          "typing_extensions")


def stdlib_home(name):
    """The usual module that exports `name` (functools for partial, logging for getLogger), or None."""
    import importlib
    for mod in COMMON:
        try:
            if hasattr(importlib.import_module(mod), name):
                return mod
        except Exception:
            continue
    return None


def imported_home(ws, rel, name, own):
    """A library the file already imports from that exports `name` (pydantic for Json), or None."""
    import importlib
    try:
        tree = ast.parse((ws / rel).read_text(errors="replace"))
    except Exception:
        return None
    mods = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and node.module.split(".")[0] not in own:
            mods.append(node.module)
        elif isinstance(node, ast.Import):
            mods += [a.name for a in node.names if a.name.split(".")[0] not in own]
    seen = []
    for mod in mods:
        for m in (mod, mod.split(".")[0]):
            if m in seen or time.time() - T0 > BUDGET:
                continue
            seen.append(m)
            try:
                if hasattr(importlib.import_module(m), name):
                    return m
            except BaseException:
                continue
    return None


def suggest(ws, names, here, support, attrs=None):
    """name -> the import line to add, found in the standard library or in the repository's own source."""
    out = {}
    stdlib = getattr(sys, "stdlib_module_names", ())
    tops = {p.name for p in ws.iterdir() if p.is_dir() and (p / "__init__.py").is_file()}
    if (ws / "src").is_dir():
        tops |= {p.name for p in (ws / "src").iterdir() if p.is_dir() and (p / "__init__.py").is_file()}
    left = set()
    for n in names:
        if n in stdlib:
            out[n] = "Add `import %s` at the top of the file." % n
        elif n in tops - support:
            subs = sorted(a for a in (attrs or {}).get(n, ()) if any(
                (ws / pre / n / (a + suf)).exists() for pre in ("", "src") for suf in (".py", "/__init__.py")))
            if subs:
                out[n] = ("`%s` is this repository's package, which the file does not import by that name. Add `%s` "
                          "at the top of the file." % (n, "`, `".join("import %s.%s" % (n, a) for a in subs[:3])))
            else:
                out[n] = ("`%s` is this repository's package, which the file does not import by that name: import "
                          "the object you need the way the file's other imports do (`from %s.<module> import "
                          "<Name>`) and use the bare name." % (n, n))
        else:
            left.add(n)
    if not left:
        return out
    defs, imps = {}, {}
    for rel in library_files(ws, support):
        if time.time() - T0 > BUDGET:
            break
        try:
            src = (ws / rel).read_text(errors="replace")
            if len(src) > 600000 or not any(n in src for n in left):
                continue
            tree = ast.parse(src)
        except Exception:
            continue
        for node in tree.body:
            got = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                got = [node.name]
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                tg = node.targets if isinstance(node, ast.Assign) else [node.target]
                got = [t.id for t in tg if isinstance(t, ast.Name)]
            for g in got:
                if g in left and rel != here:
                    defs.setdefault(g, []).append(module_of(rel))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                for a in node.names:
                    if (a.asname or a.name) in left:
                        line = "from %s import %s" % (node.module, a.name) + (" as " + a.asname if a.asname else "")
                        d = imps.setdefault(a.asname or a.name, {})
                        d[line] = d.get(line, 0) + 1
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if (a.asname or a.name) in left:
                        line = "import %s" % a.name + (" as " + a.asname if a.asname else "")
                        d = imps.setdefault(a.asname or a.name, {})
                        d[line] = d.get(line, 0) + 1
    for n in left:
        if n in imps:
            line = max(imps[n].items(), key=lambda kv: kv[1])[0]
            out[n] = "Other files here use `%s`: add that import at the top of the file." % line
        elif defs.get(n):
            mods = sorted(set(defs[n]), key=lambda m: (not m.endswith(("exceptions", "errors", "types")), len(m)))
            out[n] = "It is defined in this repository: add `from %s import %s` at the top of the file." % (mods[0], n)
        else:
            home = stdlib_home(n) or imported_home(ws, here, n, tops)
            out[n] = ("Add `from %s import %s` at the top of the file." % (home, n) if home else
                      "Import it, define it, or use the name the file already has for it.")
    return out


def excerpt(src, line, radius=3):
    lines = src.split("\n")
    lo, hi = max(1, line - radius), min(len(lines), line + radius)
    return "\n".join("  %s %4d  %s" % (">" if k == line else " ", k, lines[k - 1][:160]) for k in range(lo, hi + 1))


def main():
    ws = Path(find_workspace())
    ws = ws if str(ws) == "/workspace" else ws.resolve()
    if not ws.is_dir():
        print("RESULT: no workspace at", ws)
        return
    support = manifest_paths(ws)
    rc, _ = git(ws, "rev-parse", "--verify", "-q", "_swegemma_baseline^{commit}")
    base = "_swegemma_baseline" if rc == 0 else "HEAD"
    rc, out = git(ws, "diff", "--name-only", base)
    tracked = [l for l in out.splitlines() if l.strip()]
    rc, out = git(ws, "ls-files", "--others", "--exclude-standard")
    untracked = [l for l in out.splitlines() if l.strip() and l not in tracked]
    changed, tests = [], []
    for rel in tracked + untracked:
        if is_support(ws, rel, support) or not (ws / rel).is_file():
            continue
        (tests if is_test(rel) else changed).append((rel, rel in tracked))
    if not changed:
        print("RESULT: no source file of the repository is changed yet"
              + (" (only test or configuration files, which the graders replace with their own)" if tests else
                 " (apart from test-support files, nothing differs from the checkout)")
              + ". The fix is still to make: edit the library source, then run this again.")
        return
    problems = 0
    checked = 0
    missing = {}  # name -> [(file, line)]
    hint_of = {}
    for rel, is_tracked in changed:
        if not rel.endswith(".py"):
            continue
        f = ws / rel
        try:
            raw = f.read_bytes()
            src = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        checked += 1
        err = parse_error(src)
        if err is not None:
            fixed, fixes = (None, [])
            if err[0]:
                fixed, fixes = try_fix(src, added_flags(ws, base, rel, src.count("\n") + 1, is_tracked))
            if fixed is not None:
                try:
                    f.write_bytes(fixed.encode("utf-8"))
                    src = fixed
                    where = ", ".join(str(l) for l, _ in fixes[:6])
                    what = sorted({w for _, w in fixes})
                    print("FIXED: %s line %s: %s. The file did not compile (%s); it does now. `read_file` those lines "
                          "if you want to see them." % (rel, where, "; ".join(what), err[1]))
                except OSError:
                    fixed = None
            if fixed is None:
                problems += 1
                print("PROBLEM: %s does not compile: %s (line %d)" % (rel, err[1], err[0]))
                if err[0]:
                    print(excerpt(src, err[0]))
                print("  Fix exactly these lines with `edit_file`, as plain code with real line breaks and unescaped "
                      "quotes. If you can't see the mistake, run `git checkout -- %s` and redo the edit as a smaller one."
                      % rel if is_tracked else
                      "  Fix exactly these lines with `edit_file`, as plain code with real line breaks and unescaped quotes.")
                continue
        try:
            tree = ast.parse(src)
            new_undef = undefined_names(tree)
        except Exception:
            continue
        old_undef = {}
        if is_tracked:
            rc, old = git(ws, "show", "%s:%s" % (base, rel))
            if rc == 0:
                try:
                    old_undef = undefined_names(ast.parse(old))
                except Exception:
                    old_undef = {}
        fresh = {n: l for n, l in new_undef.items() if n not in old_undef}
        if fresh:
            attrs = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in fresh:
                    attrs.setdefault(node.value.id, set()).add(node.attr)
            hints = suggest(ws, {n for n in fresh if n not in hint_of}, rel, support, attrs)
            for n, line in sorted(fresh.items(), key=lambda kv: kv[1]):
                missing.setdefault(n, []).append((rel, line))
                hint_of.setdefault(n, hints.get(n, ""))
    for n, places in missing.items():
        problems += 1
        where = ", ".join("%s line %d" % p for p in places[:5]) + (" and %d more" % (len(places) - 5) if len(places) > 5 else "")
        print("PROBLEM: %s uses `%s`, which %s never imports or defines. %s"
              % (where, n, "that file" if len(places) == 1 else "each of those files", hint_of.get(n, "")))
    for rel, _ in tests[:3]:
        print("NOTE: %s is changed, but the graders use their own copy of the tests and configuration, so that change "
              "counts for nothing." % rel)
    n = len(changed)
    if problems:
        print("RESULT: %d problem(s) in %d changed file(s). Fix them, run this script once more, then `submit_patch`."
              % (problems, n))
    else:
        print("RESULT: OK. %d changed source file(s)%s. Now `submit_patch`."
              % (n, ": every Python file compiles and uses only names it defines or imports" if checked else ""))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # a lint that crashes must not cost the session anything
        print("RESULT: lint skipped (%r). Carry on: `submit_patch`." % (e,))
