"""Pick one of the saved attempt patches and apply it to /workspace. Stdlib only, no arguments.

Each attempt agent ends by saving `git diff` to /tmp/attempt<N>.patch and resetting the checkout. This script:
  1. also saves whatever is still in the working tree (an attempt that didn't save or reset), then resets it;
  2. drops test and config files from every patch (the grader resets them; submit_patch drops them too);
  3. for each distinct candidate: applies it, compiles the changed .py files, and runs the existing test files
     of the changed modules, comparing failures with the clean checkout;
  4. keeps candidates that apply, compile and don't add failures (falling back to those that apply and compile);
  5. among those, picks the one most similar to the others (attempts that agree are more often right), then the
     one touching more source files, then the earliest; applies it and prints a summary.
"""

import glob
import os
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True
T0 = time.time()
# ADK's skill wrapper chdirs into a temp dir before running this, so the cwd says nothing. In the scorer's
# container the checkout is /workspace and the attempts' `/tmp/attempt<k>.patch` is the real /tmp. In a
# subprocess sandbox (the Kaggle gate) bash started in the workspace (PWD) and /tmp was rewritten to TMPDIR.
if os.environ.get("WORKSPACE"):
    ROOT = os.environ["WORKSPACE"]
elif os.path.isdir("/workspace/.git"):
    ROOT = "/workspace"
elif os.path.isdir(os.path.join(os.environ.get("PWD", ""), ".git")):
    ROOT = os.environ["PWD"]
else:
    ROOT = os.path.join(os.path.dirname(os.environ.get("TMPDIR", "/nonexistent").rstrip("/")), "workspace")
TMP = "/tmp" if ROOT == "/workspace" else os.environ.get("TMPDIR", "/tmp")
# the grader resets tests and config; .adk_exec_*.py is the skill wrapper's own temp file in the workspace
PROTECTED = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)(conftest\.py|pytest\.ini|"
                       r"pyproject\.toml|setup\.cfg|tox\.ini|setup\.py)$|(^|/)\.adk_exec_[^/]*\.py$")
TEST_BUDGET_S = 150   # stop running tests after this much script time; apply/compile checks still run
TEST_TIMEOUT_S = 45


def sh(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, shell=True, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def split_files(patch):
    """[(path, chunk)] for each `diff --git` section."""
    parts = re.split(r"(?m)^(?=diff --git )", patch)
    out = []
    for p in parts:
        m = re.match(r"diff --git a/(\S+) b/(\S+)", p)
        if m:
            out.append((m.group(2), p))
    return out


def clean(patch):
    return "".join(chunk for path, chunk in split_files(patch) if not PROTECTED.search(path))


def added_lines(patch):
    return {(path, line[1:].strip()) for path, chunk in split_files(patch)
            for line in chunk.splitlines() if line.startswith("+") and not line.startswith("+++") and line[1:].strip()}


def py_files(patch):
    return [p for p, _ in split_files(patch) if p.endswith(".py")]


def test_files_for(files):
    found = []
    for f in files:
        stem = os.path.basename(f)[:-3]
        if stem == "__init__":
            stem = os.path.basename(os.path.dirname(f))
        for pat in (f"tests/test_{stem}.py", f"tests/**/test_{stem}.py", f"test/test_{stem}.py"):
            for t in sorted(glob.glob(os.path.join(ROOT, pat), recursive=True)):
                rel = os.path.relpath(t, ROOT)
                if rel not in found:
                    found.append(rel)
    return found[:2]


def failures(tests):
    """Number of failed/errored tests, or None if not run."""
    if not tests or time.time() - T0 > TEST_BUDGET_S:
        return None
    code, out = sh(f"python3 -m pytest {' '.join(tests)} -q -x -p no:cacheprovider 2>&1 | tail -5",
                   timeout=TEST_TIMEOUT_S)
    if code == 124:
        return None
    n = sum(int(x) for x in re.findall(r"(\d+) (?:failed|error)", out))
    if n == 0 and ("error" in out.lower() and "passed" not in out):
        n = 1
    return n


def apply(path, reverse=False):
    return sh(f"git apply {'-R ' if reverse else ''}--whitespace=nowarn {path}")[0] == 0


def main():
    # 1. whatever is still in the tree counts as one more candidate, then reset to the clean checkout
    sh("git add -N . 2>/dev/null")
    _, tree = sh("git diff")
    sh("git reset -q")
    if tree.strip():
        open(os.path.join(TMP, "attempt9_tree.patch"), "w").write(tree if tree.endswith("\n") else tree + "\n")
        sh(f"git apply -R --whitespace=nowarn {os.path.join(TMP, 'attempt9_tree.patch')} || git checkout -q -- .")
    # 2. candidates, cleaned and deduplicated; an identical patch from another attempt counts as a vote
    cands = []
    for p in sorted(glob.glob(os.path.join(TMP, "attempt*.patch"))):
        if p.endswith(".clean.patch"):
            continue
        body = clean(open(p, errors="replace").read())
        if not body.strip():
            continue
        same = next((c for c in cands if c["body"] == body), None)
        if same:
            same["votes"] += 1
            continue
        cp = p[:-6] + ".clean.patch"
        open(cp, "w").write(body if body.endswith("\n") else body + "\n")
        cands.append({"name": os.path.basename(p)[:-6], "path": cp, "body": body, "votes": 1})
    if not cands:
        print("No attempt produced a change. Nothing applied. Call submit_patch anyway.")
        return
    # 3. check each one
    baseline = {}
    for c in cands:
        c["applies"] = apply(c["path"])
        if not c["applies"]:
            continue
        files = py_files(c["body"])
        c["compiles"] = True
        for f in files:
            if os.path.exists(os.path.join(ROOT, f)):
                try:
                    src = open(os.path.join(ROOT, f), "rb").read()
                    compile(src, f, "exec", dont_inherit=True)
                except Exception:
                    c["compiles"] = False
        tests = test_files_for([f for f in files if not PROTECTED.search(f)])
        c["tests"] = tests
        c["fail"] = failures(tests) if c["compiles"] else None
        apply(c["path"], reverse=True)
        key = tuple(tests)
        if c["fail"] is not None and key not in baseline:
            baseline[key] = failures(tests)
        c["base"] = baseline.get(key)
    # 4. filter
    ok = [c for c in cands if c.get("applies") and c.get("compiles")]
    good = [c for c in ok if c["fail"] is None or c["base"] is None or c["fail"] <= c["base"]]
    pool = good or ok
    if not pool:
        print("No attempt's patch applies and compiles. Nothing applied. Call submit_patch anyway.")
        for c in cands:
            print(f"  {c['name']}: applies={c.get('applies')} compiles={c.get('compiles')}")
        return
    # 5. agreement, then breadth, then order
    sets = {c["name"]: added_lines(c["body"]) for c in pool}

    def agreement(c):
        a = sets[c["name"]]
        return (c["votes"] - 1) + sum(o["votes"] * len(a & sets[o["name"]]) / max(1, len(a | sets[o["name"]]))
                                      for o in pool if o is not c)

    pool.sort(key=lambda c: (-agreement(c), -len(py_files(c["body"])), c["name"]))
    best = pool[0]
    applied = apply(best["path"])
    for c in cands:
        print(f"  {c['name']} (x{c['votes']}): files={py_files(c['body'])} applies={c.get('applies')} compiles={c.get('compiles')} "
              f"tests={c.get('tests')} failures={c.get('fail')} (clean checkout: {c.get('base')})")
    print(f"{'APPLIED' if applied else 'FAILED TO APPLY'} {best['name']} ({len(cands)} distinct candidates, "
          f"{len(good)} passed the checks). Now call submit_patch.")


if __name__ == "__main__":
    main()
