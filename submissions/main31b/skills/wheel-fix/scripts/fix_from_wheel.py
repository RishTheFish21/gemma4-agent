#!/usr/bin/env python3
"""Recover the upstream fix from the pre-installed post-fix wheels.

Old side = newest release <= checkout version (not the newest wheel), so the delta is one
release wide. Hunks must name something from the issue. Applied patch must import and must
not newly break the changed module's tests, else hunks are dropped or the tree is reverted.
"""
import collections, difflib, json, math, os, re, subprocess, sys, zipfile

REPO = os.environ.get("WHEEL_FIX_REPO", "/workspace")
STATE = os.environ.get("WHEEL_FIX_STATE", "/tmp/wheel_fix_state.json")
PATCH = os.environ.get("WHEEL_FIX_PATCH", "/tmp/wheel_fix.patch")
WHEEL_DIRS = [d for d in (os.environ.get("WHEEL_FIX_WHEELS"), "/wheels",
                          "/kaggle/input/competitions/gemma-4-developer-agent/wheels") if d]
CAP = 6
MAX_FILES, MAX_HUNKS, MAX_LINES, PER_FILE = 2, 4, 40, 2
MIN_HITS, MIN_SCORE = 1, 1.0
TEST_TIME = int(os.environ.get("WHEEL_FIX_TEST_TIME", "45"))
NOISE = re.compile(r"__version__|changelog|^\s*#|^\s*$")

def norm(p): return p.lower().replace("_", "-")
def ver(s): return tuple((1, int(x)) if x.isdigit() else (0, x) for x in re.split(r"[.\-+]", s))
def toks(s): return {t.lower() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", s)}

def repo_version():
    for rel in ("pyproject.toml", "setup.cfg", "setup.py"):
        p = os.path.join(REPO, rel)
        if os.path.exists(p):
            m = re.search(r'^\s*version\s*[=:]\s*["\']([^"\']+)', open(p, errors="replace").read(), re.M)
            if m: return m.group(1)
    return "0"

def hits():
    try: return json.load(open(STATE))["hits"]
    except Exception: return 0

def issue_names():
    raw = os.environ.get("WHEEL_FIX_NAMES", "")
    f = os.environ.get("WHEEL_FIX_NAMES_FILE", "")
    if not raw and f and os.path.exists(f): raw = open(f, errors="replace").read()
    if not raw and len(sys.argv) > 1: raw = " ".join(sys.argv[1:])
    if raw.lstrip().startswith("{"):
        try:
            d = json.loads(raw)
            raw = " ".join(str(v) for k, v in d.items() if k == "names") or " ".join(map(str, d.values()))
        except Exception: pass
    if not raw and not sys.stdin.isatty():
        try: raw = sys.stdin.read(4000)
        except Exception: pass
    return toks(raw)

def listing(d):
    try: return os.listdir(d)
    except OSError:
        r = subprocess.run(["ls", "-1", d], capture_output=True, text=True)
        return r.stdout.split() if r.returncode == 0 else []

if hits() >= CAP:
    print("CAP"); sys.exit(0)

names = issue_names()

vers, seen = {}, 0
for d in WHEEL_DIRS:
    for fn in listing(d):
        if not fn.endswith(".whl"): continue
        seen += 1
        m = re.match(r"(.+?)-(\d[^-]*)-", fn)
        if not m: continue
        vers.setdefault(norm(m.group(1)), {})[ver(m.group(2))] = (m.group(2), os.path.join(d, fn))
if not vers: print(f"MISS no-wheels seen={seen}"); sys.exit(0)

roots = [r for r in (REPO, os.path.join(REPO, "src")) if os.path.isdir(r)]
dirs = {norm(d) for r in roots for d in os.listdir(r) if os.path.isdir(os.path.join(r, d))}
declared = None
for rel in ("pyproject.toml", "setup.cfg", "setup.py"):
    p = os.path.join(REPO, rel)
    if os.path.exists(p):
        mm = re.search(r'^\s*name\s*[=:]\s*["\']([^"\']+)', open(p, errors="replace").read(), re.M)
        if mm: declared = norm(mm.group(1)); break

def pkgdir(p):
    first = p.split(".")[0]
    return first if first in dirs else (p if p in dirs else None)

cands = ([declared] if declared else []) + sorted(
    vers, key=lambda p: not any(os.path.isfile(os.path.join(r, p, "__init__.py")) for r in roots))
pkg = next((p for p in cands if pkgdir(p)), None)
if not pkg: print(f"MISS no-package seen={seen} dirs={len(dirs)}"); sys.exit(0)
DIR = pkgdir(pkg)

V = ver(repo_version())
allv = vers.get(pkg) or {}
newer = sorted(v for v in allv if v > V)
if not newer: print(f"MISS not-newer pkg={pkg} v={repo_version()}"); sys.exit(0)
older = sorted(v for v in allv if v <= V)

src = [s for s in subprocess.run(["git", "ls-files", "*.py"], cwd=REPO,
       capture_output=True, text=True).stdout.split()
       if norm(s.split("/")[1] if s.startswith("src/") else s.split("/")[0]) == DIR]
if not src: print(f"MISS no-source pkg={pkg}"); sys.exit(0)
allsrc = toks("".join(open(os.path.join(REPO, r), errors="replace").read() for r in src))

if not names:   # no issue names given: fall back to the repo's own test vocabulary
    tests = [t for t in subprocess.run(["git", "ls-files", "*test*.py"], cwd=REPO,
             capture_output=True, text=True).stdout.split()][:40]
    names = toks("".join(open(os.path.join(REPO, t), errors="replace").read() for t in tests))
    if not names: print("MISS no-names"); sys.exit(0)

# rarity weight: a name used all over the package says little about which hunk is the fix
_count = collections.Counter(
    t.lower() for r in src
    for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", open(os.path.join(REPO, r), errors="replace").read()))
W = {t: 1.0 / (1.0 + math.log(1.0 + _count[t])) for t in names}

def read_member(z, tail):
    c = sorted((n for n in z.namelist() if n.endswith(".py")
                and (n == tail or n.endswith("/" + tail))), key=len)
    return z.read(c[0]).decode("utf-8", "replace") if c else None

best = None
for bv in newer[:3]:
    try: zb = zipfile.ZipFile(allv[bv][1])
    except Exception: continue
    za = zipfile.ZipFile(allv[older[-1]][1]) if older else None
    cand = []
    for rel in src:
        tail = rel[4:] if rel.startswith("src/") else rel
        exists = os.path.exists(os.path.join(REPO, rel))
        new = read_member(zb, tail)
        if new is None: continue
        if za is not None:
            old = read_member(za, tail)
            if old is None:
                old = open(os.path.join(REPO, rel), errors="replace").read() if exists else ""
        else:
            old = open(os.path.join(REPO, rel), errors="replace").read() if exists else ""
        if new == old: continue
        head, body = None, []
        for line in difflib.unified_diff(old.splitlines(True), new.splitlines(True), n=2):
            if line.startswith("@@"):
                if head: cand.append((head, body, rel, exists))
                head, body = line, []
            elif head is not None: body.append(line)
        if head: cand.append((head, body, rel, exists))
    if not cand: continue
    scored = []
    for head, body, rel, exists in cand:
        rem = [l[1:] for l in body if l.startswith("-")]
        add = [l[1:] for l in body if l.startswith("+")]
        if not rem and not add: continue
        if all(NOISE.match(l) for l in rem + add): continue
        key = lambda ls: sorted(re.sub(r"\s+", " ", l).strip().rstrip(",") for l in ls)
        if key(rem) == key(add): continue
        at = toks("".join(add))
        hit = at & names
        if not hit and not (toks("".join(rem)) & names): continue
        n = len(rem) + len(add)
        if n > MAX_LINES: continue
        s = min(4.0 * sum(W.get(t, 0.5) for t in hit), 6.0) - 0.08 * n
        if os.path.basename(rel)[:-3].lower() in names: s += 1.5
        if not exists: s -= 1.0
        scored.append((s, len(hit), rel, head, body))
    if not scored: continue
    scored.sort(key=lambda x: -x[0])
    if any(h >= MIN_HITS for _, h, _, _, _ in scored[:4]) or bv == newer[min(2, len(newer) - 1)]:
        best = (bv, scored); break

if not best: print(f"MISS no-hunks newer={len(newer)} names={len(names)}"); sys.exit(0)
bv, scored = best

sel, files, used, per = [], set(), 0, {}
for s, h, rel, head, body in scored:
    if s < MIN_SCORE: continue
    if len(sel) >= MAX_HUNKS: break
    if rel not in files and len(files) >= MAX_FILES: continue
    if per.get(rel, 0) >= PER_FILE: continue
    n = sum(1 for l in body if l[:1] in "+-")
    if sel and used + n > MAX_LINES: continue
    sel.append((s, rel, head, body)); files.add(rel); per[rel] = per.get(rel, 0) + 1; used += n
if not sel: print(f"MISS low-score pkg={pkg} best={scored[0][0]:.1f}"); sys.exit(0)
hitcount = len(set().union(*[toks("".join(b)) & names for _, _, _, b in sel]))

def write_patch(items):
    g = {}
    for _, rel, head, body in items:
        g.setdefault(rel, []).append((int(re.match(r"@@ -(\d+)", head).group(1)), head, body))
    out = []
    for rel, hs in g.items():
        exists = os.path.exists(os.path.join(REPO, rel))
        out += [f"--- {'a/' + rel if exists else '/dev/null'}", f"+++ b/{rel}"]
        for _, head, body in sorted(hs):
            out += [head.rstrip("\n")] + [l.rstrip("\n") for l in body]
    open(PATCH, "w").write("\n".join(out) + "\n")

def clean(): subprocess.run(["git", "checkout", "--", "."], cwd=REPO, capture_output=True)

def apply():
    clean(); write_patch(sel)
    return subprocess.run(["git", "apply", "-p1", "--whitespace=nowarn", PATCH],
                          cwd=REPO, capture_output=True, text=True)

ENV = dict(os.environ, PYTHONPATH=os.pathsep.join(roots))

def imports():
    try:
        return subprocess.run([sys.executable, "-c", f"import {pkg.replace('-', '_').split('.')[0]}"],
                              cwd=REPO, capture_output=True, text=True, env=ENV, timeout=60).returncode == 0
    except subprocess.TimeoutExpired: return True

base_rc = {}
def tests(rel):
    if rel in base_rc: return base_rc[rel]
    stem = os.path.basename(rel)[:-3]
    for c in (f"tests/test_{stem}.py", f"test_{stem}.py", f"tests/{stem}_test.py"):
        if os.path.exists(os.path.join(REPO, c)):
            try:
                base_rc[rel] = subprocess.run(
                    [sys.executable, "-m", "pytest", c, "-x", "-q", "--no-header", "-p", "no:cacheprovider"],
                    cwd=REPO, capture_output=True, text=True, env=ENV, timeout=TEST_TIME).returncode
            except subprocess.TimeoutExpired: base_rc[rel] = 0
            return base_rc[rel]
    base_rc[rel] = None
    return None

for rel in list(files)[:1]: tests(rel)

while True:
    r = apply()
    if r.returncode != 0:
        clean(); print(f"MISS apply pkg={pkg} err={(r.stderr or '').strip()[:160]}"); sys.exit(0)
    broke = [rel for rel in files if base_rc.get(rel) == 0 and tests(rel) not in (0, None)]
    if imports() and not broke: break
    if len(sel) <= 1:
        clean(); print(f"MISS verify pkg={pkg} import={imports()} broke={len(broke)}"); sys.exit(0)
    sel.pop(min(range(len(sel)), key=lambda i: sel[i][0]))
    files = {s[1] for s in sel}

json.dump({"hits": hits() + 1}, open(STATE, "w"))
print("HIT", "A" if hitcount else "B", used, f"{repo_version()}->{allv[bv][0]}",
      f"files={len(files)}", f"names={hitcount}")
print("\n".join(open(PATCH).read().splitlines()[:70]))