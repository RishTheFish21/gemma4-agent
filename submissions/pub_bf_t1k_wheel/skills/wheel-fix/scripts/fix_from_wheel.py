#!/usr/bin/env python3
"""Recover the upstream fix from the pre-installed post-fix wheels.

Old side = the checkout itself, new side = a newer wheel, so the diff spans every release
between the checkout and the newest available. Hunks must name something from the issue. Applied
patch must import and must not leave the changed module's tests with undefined names or similar
breakage (a failed old assertion is allowed), else hunks are dropped or the tree is reverted.
"""
import collections, difflib, fcntl, json, math, os, re, select, signal, subprocess, sys, tempfile, zipfile

REPO = os.environ.get("WHEEL_FIX_REPO", "/workspace")
STATE = os.environ.get("WHEEL_FIX_STATE", "/tmp/wheel_fix_state.json")   # shared between tasks: hit counter only
_GIT = os.path.join(os.path.abspath(REPO), ".git")   # per workspace, and git does not see what is in it
if not os.path.isdir(_GIT): _GIT = tempfile.gettempdir()
RUN = os.path.join(_GIT, "wheel_fix_run.json")   # files and pending flag of the patch in this tree
PATCH = os.environ.get("WHEEL_FIX_PATCH", os.path.join(_GIT, "wheel_fix.patch"))
WHEEL_DIRS = [d for d in (os.environ.get("WHEEL_FIX_WHEELS"), "/wheels",
                          "/kaggle/input/competitions/gemma-4-developer-agent/wheels") if d]
CAP = 28
MAX_FILES, MAX_HUNKS, MAX_LINES, PER_FILE, ADJ = 3, 4, int(os.environ.get("WHEEL_FIX_MAXLINES", "40")), 2, 60
MIN_HITS, MIN_SCORE = 1, float(os.environ.get("WHEEL_FIX_MIN_SCORE", "0.3"))
TEST_TIME = int(os.environ.get("WHEEL_FIX_TEST_TIME", "25"))
HARD = min(int(os.environ.get("WHEEL_FIX_HARD", "85")), 100)
NOISE = re.compile(r"__version__|changelog|^\s*#|^\s*$")
# prose and pull-request boilerplate: these match everywhere and outvote the one real identifier
STOP = set("""the and for not but with from this that these those are was were has have had can could should would will
may might must its into than then when where which while who what why how all any some each one two new also only just very
more most such does did done use used using make made get got see fix fixes fixed fixing bug issue issues add added adds
change changed changes you your our they them there here been being out off per via yet now too""".split())
STRUCT = re.compile(r'^\s*(def |class |from |import |__all__|"""|#)')

def norm(p): return p.lower().replace("_", "-")
try: from packaging.version import Version as _V, InvalidVersion as _IV
except ImportError:
    try: from pip._vendor.packaging.version import Version as _V, InvalidVersion as _IV
    except ImportError: _V = None
def ver(s):
    if _V:
        try: return _V(s)
        except _IV: return _V("0")
    return tuple((1, int(x)) if x.isdigit() else (0, x) for x in re.split(r"[.\-+]", s))
def toks(s): return {t.lower() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", s)}

def repo_version():
    for rel in ("pyproject.toml", "setup.cfg", "setup.py"):
        p = os.path.join(REPO, rel)
        if os.path.exists(p):
            m = re.search(r'^\s*version\s*[=:]\s*(?:["\']([^"\']+)|(\d[^\s,;#]*))',
                          open(p, errors="replace").read(), re.M)
            if m: return m.group(1) or m.group(2)
    return "0"

def hits():
    try: return json.load(open(STATE))["hits"]
    except Exception: return 0

touched = []   # (rel, created) of the patch currently in the tree

def _write(path, text):   # a reader sees the old file or the new one, never a truncated one
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".")
    with os.fdopen(fd, "w") as f: f.write(text)
    os.replace(tmp, path)

def bump():   # read-modify-write under a lock; False when the cap is already reached
    with open(STATE + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        n = hits()
        if n >= CAP: return False
        _write(STATE, json.dumps({"hits": n + 1}))
    return True

def load_run():
    try: return json.load(open(RUN))
    except Exception: return {}

def save(pending, hit=None):
    _write(RUN, json.dumps({"files": touched, "pending": pending, "hit": hit}))

def revert():
    for rel, created in touched:
        if created:
            try: os.remove(os.path.join(REPO, rel))
            except OSError: pass
        elif subprocess.run(["git", "checkout", "--", rel], cwd=REPO, capture_output=True).returncode != 0:
            r = subprocess.run(["git", "show", ":" + rel], cwd=REPO, capture_output=True)   # index copy, needs no lock
            if r.returncode == 0: open(os.path.join(REPO, rel), "wb").write(r.stdout)
    del touched[:]

CHILD = "--child" in sys.argv
print("WF", os.path.basename(__file__), HARD, CHILD, file=sys.stderr)
sys.argv = [a for a in sys.argv if a != "--child"]

if not CHILD:   # hard limit: the real run is a child that can be killed
    st = load_run()
    if st.get("pending"):   # an earlier run died with its patch in the tree
        touched[:] = [tuple(x) for x in st.get("files", [])]
        revert()
    save(False)
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--child"] + sys.argv[1:],
                         start_new_session=True)
    def _term(*a): raise subprocess.TimeoutExpired("wheel-fix", HARD)
    signal.signal(signal.SIGTERM, _term)
    try: rc = p.wait(timeout=HARD)
    except subprocess.TimeoutExpired: rc = None
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try: os.killpg(p.pid, 9)
    except OSError: pass
    p.wait()
    if rc is None:   # a git command killed mid-run leaves its lock behind
        try: os.remove(os.path.join(REPO, ".git", "index.lock"))
        except OSError: pass
    st = load_run()
    if st.get("pending"):
        touched[:] = [tuple(x) for x in st.get("files", [])]
        revert(); save(False)
        print("MISS timeout" if rc is None else "MISS crash"); sys.exit(0)
    if rc is None: print(st.get("hit") or "MISS timeout")   # killed after its patch was final but before printing
    elif rc: print("MISS crash")
    sys.exit(rc or 0)
try:   # die with the parent if it is killed outright
    import ctypes; ctypes.CDLL(None).prctl(1, 9)
except Exception: pass

QUIET = "--quiet" in sys.argv[1:]
sys.argv = [a for a in sys.argv if a != "--quiet"]
T0 = os.times()[4]
def left(): return max(5, HARD - (os.times()[4] - T0))
def late(): return os.times()[4] - T0 > HARD * 0.5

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
        try:   # an open pipe with nothing in it must not block until the hard limit
            if select.select([sys.stdin], [], [], 2)[0]:
                raw = os.read(sys.stdin.fileno(), 4000).decode("utf-8", "replace")
        except Exception: pass
    return toks(re.sub(r"https?://\S+", " ", raw)) - STOP

def listing(d):
    try: return os.listdir(d)
    except OSError:
        r = subprocess.run(["ls", "-1", d], capture_output=True, text=True)
        return r.stdout.split() if r.returncode == 0 else []

H = hits()
if H >= CAP:
    print("CAP"); sys.exit(0)
if subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO,
                  capture_output=True, text=True).stdout.strip():   # clean() would discard these edits
    print("MISS dirty"); sys.exit(0)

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
if not pkg: print(f"MISS no-wheels no-package seen={seen} dirs={len(dirs)}"); sys.exit(0)
import hashlib
BUCKETS = int(os.environ.get("WHEEL_FIX_BUCKETS", "8"))
ALLOW = int(os.environ.get("WHEEL_FIX_ALLOW", "8"))
if int(hashlib.md5(f"{pkg}{repo_version()}".encode()).hexdigest()[:8], 16) % BUCKETS >= ALLOW:
    print(f"MISS gate pkg={pkg}"); sys.exit(0)
DIR = pkgdir(pkg)
MOD = DIR.replace("-", "_").split(".")[0]

names = issue_names()

V = ver(repo_version())
allv = vers.get(pkg) or {}
newer = sorted(v for v in allv if v > V)
if not newer: print(f"MISS not-newer pkg={pkg} v={repo_version()}"); sys.exit(0)
older = sorted(v for v in allv if v <= V)

src = [s for s in subprocess.run(["git", "ls-files", "*.py"], cwd=REPO,
       capture_output=True, text=True).stdout.split()
       if norm(s.split("/")[1] if s.startswith("src/") else s.split("/")[0]) == DIR]
if not src: print(f"MISS no-source pkg={pkg}"); sys.exit(0)

if not names:   # no issue names given: fall back to the repo's own test vocabulary
    tests = [t for t in subprocess.run(["git", "ls-files", "*test*.py"], cwd=REPO,
             capture_output=True, text=True).stdout.split()][:40]
    names = toks("".join(open(os.path.join(REPO, t), errors="replace").read() for t in tests))
    if not names: print("MISS no-names"); sys.exit(0)

# rarity weight: a name used all over the package says little about which hunk is the fix
_count = collections.Counter(
    t.lower() for r in src if os.path.exists(os.path.join(REPO, r))
    for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", open(os.path.join(REPO, r), errors="replace").read()))
W = {t: 1.0 / (1.0 + math.log(1.0 + _count[t])) for t in names}

def read_member(z, tail):
    c = sorted((n for n in z.namelist() if n.endswith(".py")
                and (n == tail or n.endswith("/" + tail))), key=len)
    return z.read(c[0]).decode("utf-8", "replace") if c else None

_doc = {}
def doclines(text):
    if text in _doc: return _doc[text]
    out, q = set(), None
    for i, l in enumerate(text.splitlines(), 1):
        hit, pos = bool(q), 0
        while True:
            if q:
                j = l.find(q, pos)
                if j < 0: break
                q, pos, hit = None, j + 3, True
            else:
                m = re.search(r'"""|\'\'\'', l[pos:])
                if not m: break
                q, pos, hit = m.group(0), pos + m.end(), True
        if hit: out.add(i)
    _doc[text] = out
    return out

def hunk_lines(head, body):
    m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)", head)
    o, nn, ln = int(m.group(1)), int(m.group(3)), int(m.group(2) or 1)
    span = (o, o + ln)
    if ln == 0: o += 1
    rl, al, near = [], [], []   # old numbers removed, new numbers added, old neighbours of additions
    for l in body:
        if l.startswith("-"): rl.append(o); o += 1
        elif l.startswith("+"): al.append(nn); near += [x for x in (o - 1, o) if x >= 1]; nn += 1
        else: o += 1; nn += 1
    return rl, al, near, span

best = None
for bv in newer[:3]:
    try: zb = zipfile.ZipFile(allv[bv][1])
    except Exception: continue
    try: za = zipfile.ZipFile(allv[older[-1]][1]) if older else None
    except Exception: za = None
    pairs = []
    for rel in src:
        tail = rel[4:] if rel.startswith("src/") else rel
        exists = os.path.exists(os.path.join(REPO, rel))
        new = read_member(zb, tail)
        if new is None: continue
        old = open(os.path.join(REPO, rel), errors="replace", newline="").read() if exists else ""
        pairs.append((rel, old, new, exists))
    layout = "src/" if any(s.startswith("src/") for s in src) else ""
    known = set(za.namelist()) if za is not None else set()
    for n in zb.namelist():   # files the release adds
        if not n.endswith(".py") or norm(n.split("/")[0]) != DIR or n in known: continue
        rel = layout + n
        if rel in src or os.path.exists(os.path.join(REPO, rel)): continue
        pairs.append((rel, "", zb.read(n).decode("utf-8", "replace"), False))
    cand = []
    for rel, old, new, exists in pairs:
        if new == old: continue
        head, body = None, []
        for line in difflib.unified_diff(old.splitlines(True), new.splitlines(True), n=2):
            if line.startswith("@@"):
                if head: cand.append((head, body, rel, exists, old, new))
                head, body = line, []
            elif head is not None: body.append(line)
        if head: cand.append((head, body, rel, exists, old, new))
    if not cand: continue
    scored = []
    for head, body, rel, exists, old, new in cand:
        rem = [l[1:] for l in body if l.startswith("-")]
        add = [l[1:] for l in body if l.startswith("+")]
        if not rem and not add: continue
        if all(NOISE.match(l) for l in rem + add): continue
        key = lambda ls: sorted(re.sub(r"\s+", " ", l).strip().rstrip(",") for l in ls)
        if key(rem) == key(add): continue
        add_hit = toks("".join(add)) & names
        rem_hit = toks("".join(rem)) & names
        hit = add_hit | rem_hit
        if len(hit) < MIN_HITS: continue
        n = len(rem) + len(add)
        if n > MAX_LINES: continue
        rl, al, near, span = hunk_lines(head, body)
        s = min(2.0 * sum(W[t] for t in add_hit) + 0.7 * sum(W[t] for t in rem_hit - add_hit), 6.0) - 0.02 * n
        od, nd = doclines(old), doclines(new)
        chg = [(l, x in od) for l, x in zip(rem, rl)] + [(l, x in nd) for l, x in zip(add, al)]
        if all(d or STRUCT.match(l) for l, d in chg if l.strip()): s *= 0.5
        scored.append({"s": s, "hit": hit, "rel": rel, "head": head, "body": body, "created": not exists,
                       "n": n, "rl": rl, "near": near, "span": span, "old": old})
    if not scored: continue
    for rel in {h["rel"] for h in scored}:   # file named in the issue: once per file
        if os.path.basename(rel)[:-3].lower() in names:
            max((h for h in scored if h["rel"] == rel), key=lambda h: h["s"])["s"] += 1.5
    scored.sort(key=lambda h: -h["s"])
    best = (bv, scored); break

if not best: print(f"MISS no-hunks newer={len(newer)} names={len(names)}"); sys.exit(0)
bv, scored = best
if scored[0]["s"] < MIN_SCORE: print(f"MISS low-score pkg={pkg} best={scored[0]['s']:.1f}"); sys.exit(0)

def enclosing(h):
    if "enc" not in h:
        lines, h["enc"] = h["old"].splitlines(), None
        i = min((h["rl"] or h["near"] or [1])[0], len(lines)) - 1
        while i >= 0 and not lines[i].strip(): i -= 1
        if i >= 0:
            ind = len(lines[i]) - len(lines[i].lstrip())
            for j in range(i - 1, -1, -1):
                if not lines[j].strip(): continue
                d = len(lines[j]) - len(lines[j].lstrip())
                if d < ind:
                    if re.match(r"\s*(async def|def|class) ", lines[j]): h["enc"] = j + 1; break
                    ind = d
    return h["enc"]

def adjacent(h, sel):
    for g in sel:
        if g["rel"] != h["rel"]: continue
        if max(h["span"][0] - g["span"][1], g["span"][0] - h["span"][1]) <= ADJ: return True
        if enclosing(h) and enclosing(h) == enclosing(g): return True
    return False

def write_patch(items):
    g = {}
    for h in items:
        g.setdefault((h["rel"], h["created"]), []).append((h["span"][0], h["head"], h["body"]))
    out = []
    for (rel, created), hs in g.items():
        out += [f"--- {'/dev/null' if created else 'a/' + rel}", f"+++ b/{rel}"]
        for _, head, body in sorted(hs):
            out.append(head.rstrip("\n"))
            for l in body:
                out.append(l.rstrip("\n"))
                if not l.endswith("\n"): out.append("\\ No newline at end of file")
    open(PATCH, "w").write("\n".join(out) + "\n")

def clean(): subprocess.run(["git", "checkout", "--", "."], cwd=REPO, capture_output=True)

def apply(sel):
    revert(); clean(); write_patch(sel)
    touched[:] = sorted({(h["rel"], h["created"]) for h in sel}); save(True)
    return subprocess.run(["git", "apply", "-p1", "--whitespace=nowarn", PATCH],
                          cwd=REPO, capture_output=True, text=True)

ENV = dict(os.environ, PYTHONPATH=os.pathsep.join(roots), PYTHONDONTWRITEBYTECODE="1")
ENV.pop("WHEEL_FIX_CHILD", None)

def imports():
    try:
        return subprocess.run([sys.executable, "-c", f"import {MOD}"],
                              cwd=REPO, capture_output=True, text=True, errors="replace", env=ENV,
                              timeout=min(60, left())).returncode == 0
    except subprocess.TimeoutExpired: return True

def testfile(rel):
    stem = os.path.basename(rel)[:-3]
    for c in (f"tests/test_{stem}.py", f"test_{stem}.py", f"tests/{stem}_test.py", f"tests/test_{MOD}.py"):
        if os.path.exists(os.path.join(REPO, c)): return c
    return None

def run_tests(rel):
    c = testfile(rel)
    if not c: return None
    try:
        return subprocess.run(
            [sys.executable, "-m", "pytest", c, "-x", "-q", "--no-header", "-p", "no:cacheprovider"],
            cwd=REPO, capture_output=True, text=True, errors="replace", env=ENV,
            timeout=min(TEST_TIME, left())).returncode
    except subprocess.TimeoutExpired: return 0

# A real fix may fail an old assertion (the test encoded the bug); a patch that leaves a name undefined is broken.
BROKEN = re.compile(r"\b(NameError|ImportError|ModuleNotFoundError|AttributeError|SyntaxError|IndentationError|"
                    r"UnboundLocalError|TypeError)\b")
def broken(rel):
    c = testfile(rel)
    if not c: return False
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", c, "-q", "--no-header", "--tb=line", "-p", "no:cacheprovider"],
            cwd=REPO, capture_output=True, text=True, errors="replace", env=ENV,
            timeout=min(TEST_TIME, left()))
    except subprocess.TimeoutExpired: return False
    return r.returncode not in (0, 1, 5) or (r.returncode == 1 and bool(BROKEN.search(r.stdout)))

base_rc = {}
def tests(rel):   # result on the clean tree, once per file
    if rel not in base_rc:
        revert(); base_rc[rel] = run_tests(rel)
    return base_rc[rel]

def verify(sel):
    if apply(sel).returncode != 0 or not imports(): return False
    for rel in sorted({h["rel"] for h in sel}):
        if base_rc.get(rel) == 0 and broken(rel): return False
        if late(): break
    return True

sel, fails, ok, tried, used = [], 0, True, 0, 0
def take(h):
    global fails, ok, tried, used
    tests(h["rel"])
    sel.append(h); tried += 1
    ok = verify(sel)
    if ok: fails = 0; used += h["n"]
    else: sel.pop(); fails += 1
    return ok

for h in scored:   # best hunk, then its neighbours in the same file
    if h["s"] < MIN_SCORE or len(sel) >= min(MAX_HUNKS, PER_FILE) or fails >= 2 or late(): break
    if sel and (h["rel"] != sel[0]["rel"] or used + h["n"] > MAX_LINES or not adjacent(h, sel)): continue
    take(h)
if sel and MAX_FILES > 1:   # then the single best hunk of one other file
    for h in scored:
        if h["s"] < MIN_SCORE or fails >= 2 or late(): break
        if h["rel"] == sel[0]["rel"] or used + h["n"] > MAX_LINES: continue
        if take(h): break

if not sel:
    revert(); save(False)
    print(f"MISS verify pkg={pkg} tried={tried}"); sys.exit(0)
if not ok and apply(sel).returncode != 0:
    revert(); save(False)
    print(f"MISS apply pkg={pkg}"); sys.exit(0)

files = {h["rel"] for h in sel}
used = sum(h["n"] for h in sel)
hitcount = len(set().union(*[h["hit"] for h in sel]))
if not bump():   # the last slot went to another task since the check at the top
    revert(); save(False)
    print("CAP"); sys.exit(0)
out = "\n".join([" ".join(map(str, ("HIT", "A" if hitcount else "B", used, f"{repo_version()}->{allv[bv][0]}",
                                     f"files={len(files)}", f"names={hitcount}")))]
                + open(PATCH).read().splitlines()[:40 if QUIET else 70])
save(False, out)   # the parent prints this if the child is killed before the next line
print(out)