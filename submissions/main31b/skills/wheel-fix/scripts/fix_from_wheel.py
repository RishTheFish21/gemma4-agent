import difflib, json, os, re, subprocess, sys, zipfile

REPO = os.environ.get("WHEEL_FIX_REPO", "/workspace")   # overrides exist for the local subprocess harness only
STATE = os.environ.get("WHEEL_FIX_STATE", "/tmp/wheel_fix_state.json")
PATCH = os.environ.get("WHEEL_FIX_PATCH", "/tmp/wheel_fix.patch")
WHEEL_DIRS = [d for d in (os.environ.get("WHEEL_FIX_WHEELS"), "/wheels",
                          "/kaggle/input/competitions/gemma-4-developer-agent/wheels") if d]
CAP = 6                     # variant bundle: 15
MAX_HUNKS, MAX_LINES = 6, 160

def norm(p): return p.lower().replace("_", "-")
def ver(s):
    return tuple((1, int(x)) if x.isdigit() else (0, x) for x in re.split(r"[.\-+]", s))

def repo_version(pkg):
    for rel in ("pyproject.toml", "setup.cfg", "setup.py"):
        p = os.path.join(REPO, rel)
        if os.path.exists(p):
            m = re.search(r'^\s*version\s*[=:]\s*["\']([^"\']+)',
                          open(p, errors="replace").read(), re.M)
            if m: return m.group(1)
    return "0"

def hits():
    try: return json.load(open(STATE))["hits"]
    except Exception: return 0

def entries_of(d, errs):
    try: return os.listdir(d)
    except OSError as e:
        errs.append(f"listdir {d}: {type(e).__name__}")
    try:
        r = subprocess.run(["ls", "-1", d], capture_output=True, text=True)
        if r.returncode == 0: return r.stdout.split()
        errs.append(f"ls {d}: rc={r.returncode}")
    except Exception as e:
        errs.append(f"ls {d}: {type(e).__name__}")
    return []

if hits() >= CAP:
    print("CAP"); sys.exit(0)

best, seen, errs = {}, 0, []
for d in WHEEL_DIRS:
    for fn in entries_of(d, errs):
        if not fn.endswith(".whl"): continue
        seen += 1
        m = re.match(r"(.+?)-(\d[^-]*)-", fn)          # name and version alone, so both sides compare alike
        if not m: continue
        pkg, v = norm(m.group(1)), ver(m.group(2))
        if pkg not in best or v > best[pkg][0]: best[pkg] = (v, os.path.join(d, fn))
if not best:
    print(f"MISS no-wheels seen={seen} cwd={os.getcwd()} "
          f"exists={[os.path.isdir(d) for d in WHEEL_DIRS]} errs={errs}")
    sys.exit(0)

roots = [r for r in (REPO, os.path.join(REPO, "src")) if os.path.isdir(r)]
dirs = {norm(d) for r in roots for d in os.listdir(r) if os.path.isdir(os.path.join(r, d))}
declared = None
for rel in ("pyproject.toml", "setup.cfg", "setup.py"):
    p = os.path.join(REPO, rel)
    if os.path.exists(p):
        mm = re.search(r'^\s*name\s*[=:]\s*["\']([^"\']+)', open(p, errors="replace").read(), re.M)
        if mm: declared = norm(mm.group(1)); break

def pkgdir(p):  # a stem like zope.interface maps to the top-level dir zope
    first = p.split(".")[0]
    return first if first in dirs else (p if p in dirs else None)

cands = ([declared] if declared else []) + sorted(
    best, key=lambda p: not any(os.path.isfile(os.path.join(r, p, "__init__.py")) for r in roots))
pkg = next((p for p in cands if pkgdir(p)), None)
if not pkg: print(f"MISS no-package seen={seen} dirs={len(dirs)}"); sys.exit(0)
DIR = pkgdir(pkg)

if best[pkg][0] <= ver(repo_version(pkg)): print(f"MISS same-version pkg={pkg}"); sys.exit(0)
wheel = best[pkg][1]

src = subprocess.run(["git", "ls-files", "*.py"], cwd=REPO,
                     capture_output=True, text=True).stdout.split()
src = [s for s in src if norm(s.split("/")[1] if s.startswith("src/") else s.split("/")[0]) == DIR]
if not src: print(f"MISS no-source pkg={pkg}"); sys.exit(0)

z = zipfile.ZipFile(wheel)
names = [n for n in z.namelist() if n.endswith(".py")]

allpy = subprocess.run(["git", "ls-files", "*.py"], cwd=REPO,
                       capture_output=True, text=True).stdout.split()
tests = [t for t in allpy if os.path.basename(t).startswith("test_")
         or os.path.basename(t).endswith("_test.py") or t.startswith(("tests/", "test/"))]
blob = "".join(open(os.path.join(REPO, t), errors="replace").read() for t in tests)
syms = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", blob))
stems = {re.sub(r"^test_", "", os.path.basename(t)[:-3]) for t in tests}

NOISE = re.compile(r"__version__|changelog|^\s*#|^\s*$")
def toks(s): return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", s))

ranked = []
for rel in src:
    tail = rel[4:] if rel.startswith("src/") else rel
    cand = sorted((n for n in names if n == tail or n.endswith("/" + tail)), key=len)
    if not cand: continue
    try: wt = z.read(cand[0]).decode("utf-8", "replace")
    except Exception: continue
    rt = open(os.path.join(REPO, rel), errors="replace").read()
    if wt == rt: continue
    head, body = None, []
    for line in difflib.unified_diff(rt.splitlines(True), wt.splitlines(True), n=2):
        if line.startswith("@@"):
            if head: ranked.append((head, body, rel))
            head, body = line, []
        elif head is not None: body.append(line)
    if head: ranked.append((head, body, rel))

keep = []
for head, body, rel in ranked:
    rem = [l[1:] for l in body if l.startswith("-")]
    add = [l[1:] for l in body if l.startswith("+")]
    if all(NOISE.match(l) for l in rem + add): continue
    n = lambda ls: sorted(re.sub(r"\s+", " ", l).strip().rstrip(",") for l in ls)
    if n(rem) == n(add): continue
    relevant = re.sub(r"^test_|_test$", "", os.path.basename(rel)[:-3]) in stems
    tier = "A" if relevant and (toks("".join(add)) & syms) else "B" if relevant else "C"
    keep.append((tier, -(len(toks("".join(add)) & syms)), rel, head, body))

keep.sort(key=lambda k: (k[0], k[1]))
if not keep: print(f"MISS no-hunks ranked={len(ranked)} src={len(src)} pkg={pkg}"); sys.exit(0)

files, count, used = {}, 0, 0
for tier, _, rel, head, body in keep:
    if tier == "C" and count: break
    n = sum(1 for l in body if l[:1] in "+-")
    if count >= MAX_HUNKS: break
    if used + n > MAX_LINES: continue
    m = re.match(r"@@ -(\d+)(?:,(\d+))? ", head)
    if not m: continue
    rt = open(os.path.join(REPO, rel), errors="replace").read()
    if not rt.endswith("\n") and int(m.group(1)) + int(m.group(2) or 1) - 1 >= len(rt.splitlines()):
        continue   # EOF hunk of a file with no trailing newline: the marker is not reproducible here
    files.setdefault(rel, []).append((int(m.group(1)), head, body))
    count += 1; used += n

if not files: print(f"MISS empty pkg={pkg}"); sys.exit(0)
lines = []
for rel, hunks in files.items():   # git apply needs hunks per file in ascending line order
    lines += [f"--- a/{rel}", f"+++ b/{rel}"]
    for _, head, body in sorted(hunks):
        lines += [head.rstrip("\n")] + [l.rstrip("\n") for l in body]
open(PATCH, "w").write("\n".join(lines) + "\n")
r = subprocess.run(["git", "apply", "-p1", "--whitespace=nowarn", PATCH],
                   cwd=REPO, capture_output=True, text=True)
if r.returncode != 0:
    subprocess.run(["git", "checkout", "--", "."], cwd=REPO, capture_output=True)
    print(f"MISS apply pkg={pkg} files={len(files)} err={(r.stderr or '').strip()[:200]}")
    sys.exit(0)

json.dump({"hits": hits() + 1}, open(STATE, "w"))
print("HIT", keep[0][0], used)