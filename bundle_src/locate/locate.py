"""Rank the places in the checkout that a task description most likely refers to. Stdlib only.

    locate.py --issue "<the task title and description, pasted>"  [--top 6]

Indexes every non-test .py file: one entry per function/method/class (name, qualified name, file path,
signature, docstring, string literals, identifiers), plus one entry per module's top-level code. Ranks entries
with BM25F-style scoring of the description's words, with extra weight for words that look like code
(`backticked`, snake_case, CamelCase, dotted.names, file paths) and for exact name matches. Prints the best
files, the best symbols in each with line ranges, and the source of the top symbols with line numbers.
"""
import ast
import math
import os
import re
import sys
import time

sys.dont_write_bytecode = True
T0 = time.time()

if os.environ.get("WORKSPACE"):
    ROOT = os.environ["WORKSPACE"]
elif os.path.isdir("/workspace/.git"):
    ROOT = "/workspace"
elif os.path.isdir(os.path.join(os.environ.get("PWD", ""), ".git")):
    ROOT = os.environ["PWD"]
else:
    ROOT = os.path.join(os.path.dirname(os.environ.get("TMPDIR", "/nonexistent").rstrip("/")), "workspace")

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".tox", ".venv", "venv", "build", "dist", ".eggs", "site-packages",
             "docs_src", "docs", "doc", "examples", "example", "benchmarks", "benchmark", "tools", "scripts", ".github"}
TEST_RE = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)conftest\.py$")
STOP = set("""a an the and or but if then else for while of to in on at by with from into is are was were be been being
it its this that these those as not no yes do does did done can could should would will may might must have has had
i we you they he she them our your their my me us so such than too very just also only any all each both more most
some other new now when where which who whom whose what why how there here out up down over under again
fix fixes fixed fixing bug bugs issue issues pr pull request add adds added adding remove removes removed update updates
updated change changes changed changing make makes made use uses used using support supports allow allows allowed
type types checklist feature features documentation docstrings tests test other please thanks thank closes close
resolves resolve see related description summary motivation before after example examples currently instead
python code file files line lines work works working via like etc eg ie one two get set ve ll re don doesn isn
ran black isort mypy changelog md contributors contributing read ensure passes pass relevant doc docs checked box
http https www github com org issuecomment""".split())
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def subwords(tok):
    """`get_HTTPResponse2` -> get, http, response, 2, plus the whole token lowercased."""
    out = []
    for part in tok.split("_"):
        if part:
            out.extend(m.group(0).lower() for m in CAMEL.finditer(part))
    return out


def stem(w):
    for suf in ("ings", "ing", "ies", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def tokens(text):
    out = []
    for m in WORD.finditer(text):
        t = m.group(0)
        low = t.lower()
        subs = subwords(t)
        if len(subs) > 1:
            out.append(low)
        out.extend(stem(s) for s in subs if len(s) > 1)
    return out


class Entry:
    __slots__ = ("path", "qual", "name", "kind", "start", "end", "fields", "score", "why")


def node_fields(path, qual, name, node, src_lines):
    """Field -> token list. Fields get different weights in scoring."""
    seg = "\n".join(src_lines[node.lineno - 1: getattr(node, "end_lineno", node.lineno)])
    doc = ""
    try:
        doc = ast.get_docstring(node) or ""
    except Exception:
        pass
    strings = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and len(sub.value) < 400:
            strings.append(sub.value)
    return {
        "name": tokens(name) + [name.lower()],
        "qual": tokens(qual),
        "path": tokens(os.path.splitext(path)[0].replace("/", " ")),
        "doc": tokens(doc),
        "str": tokens(" ".join(strings)),
        "body": tokens(seg),
    }


def index_file(path, entries):
    full = os.path.join(ROOT, path)
    try:
        if os.path.getsize(full) > 600_000:
            return
        src = open(full, encoding="utf-8", errors="replace").read()
        tree = ast.parse(src)
    except Exception:
        return
    lines = src.splitlines()
    covered = [False] * (len(lines) + 2)

    def add(node, qual, kind):
        e = Entry()
        e.path, e.qual, e.name, e.kind = path, qual, node.name, kind
        e.start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        e.end = getattr(node, "end_lineno", node.lineno)
        e.fields = node_fields(path, qual, node.name, node, lines)
        entries.append(e)

    def walk(body, prefix, depth):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(node, prefix + node.name, "def")
                for i in range(node.lineno, getattr(node, "end_lineno", node.lineno) + 1):
                    covered[i] = True
            elif isinstance(node, ast.ClassDef):
                # the class entry covers only its header, docstring and class-level statements
                e = Entry()
                e.path, e.qual, e.name, e.kind = path, prefix + node.name, node.name, "class"
                e.start, e.end = node.lineno, getattr(node, "end_lineno", node.lineno)
                methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
                head = [ln for ln in range(node.lineno, e.end + 1)
                        if not any(m.lineno <= ln <= getattr(m, "end_lineno", m.lineno) for m in methods)]
                seg = "\n".join(lines[i - 1] for i in head[:400])
                e.fields = {"name": tokens(node.name) + [node.name.lower()], "qual": tokens(e.qual),
                            "path": tokens(os.path.splitext(path)[0].replace("/", " ")),
                            "doc": tokens(ast.get_docstring(node) or ""), "str": [], "body": tokens(seg)}
                entries.append(e)
                for i in head:
                    covered[i] = True
                if depth < 2:
                    walk(node.body, prefix + node.name + ".", depth + 1)
    walk(tree.body, "", 0)
    # module-level code that no def/class covers (constants, regexes, tables): chunks of up to 60 lines
    rest = [i for i in range(1, len(lines) + 1) if not covered[i] and lines[i - 1].strip()]
    chunk = []
    for i in rest + [None]:
        if i is not None and (not chunk or (i - chunk[-1] <= 3 and len(chunk) < 60)):
            chunk.append(i)
            continue
        if chunk and len(chunk) >= 1:
            seg = "\n".join(lines[j - 1] for j in chunk)
            if len(seg.strip()) > 20:
                e = Entry()
                e.path, e.qual, e.name, e.kind = path, "<module code>", "", "module"
                e.start, e.end = chunk[0], chunk[-1]
                e.fields = {"name": [], "qual": [], "path": tokens(os.path.splitext(path)[0].replace("/", " ")),
                            "doc": [], "str": [], "body": tokens(seg)}
                entries.append(e)
        chunk = [i] if i is not None else []


def list_py():
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        rel = os.path.relpath(dirpath, ROOT)
        rel = "" if rel == "." else rel
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                       and not d.endswith(".egg-info")]
        for f in filenames:
            if f.endswith(".py") and not f.startswith(".adk_exec_"):
                p = os.path.join(rel, f) if rel else f
                if not TEST_RE.search(p) and f not in ("setup.py", "conftest.py", "noxfile.py"):
                    out.append(p)
    return sorted(out)


FIELD_W = {"name": 4.0, "qual": 2.0, "path": 2.5, "doc": 1.2, "str": 1.5, "body": 1.0}
CODEY = re.compile(r"`([^`\n]{1,80})`|\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)\b|"
                   r"\b([a-z0-9]+(?:_[a-z0-9]+)+|_[a-z0-9_]+|[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+|[a-z]+[A-Z][A-Za-z0-9]*)\b|"
                   r"\b([A-Za-z_][A-Za-z0-9_]*)\(")
PATHY = re.compile(r"[\w./-]+\.py\b")
TEMPLATE_LINE = re.compile(r"^\s*-\s*\[[ xX]\]|^\s*#+\s*(type of changes|checklist|description)\s*$|"
                           r"^\s*<!--|CONTRIBUTING|CHANGELOG|^\s*please describe", re.I)
URL = re.compile(r"https?://\S+")


def build_query(issue):
    """Word -> weight. The title counts double; code-looking words triple; template lines are dropped."""
    lines = [ln for ln in issue.replace("\r", "").split("\n") if not TEMPLATE_LINE.search(ln)]
    text = URL.sub(" ", "\n".join(lines))
    title = lines[0] if lines else ""
    weights = {}
    names = set()   # exact identifiers the description names

    def bump(tok_list, w):
        for t in tok_list:
            if t in STOP or len(t) < 2 or t.isdigit():
                continue
            weights[t] = max(weights.get(t, 0.0), w)

    bump(tokens(text), 1.0)
    bump(tokens(URL.sub(" ", title)), 2.0)
    for m in CODEY.finditer(text):
        frag = next(g for g in m.groups() if g)
        for ident in WORD.findall(frag):
            if ident.lower() in STOP or len(ident) < 3:
                continue
            names.add(ident.lower())
            bump(tokens(ident), 3.0)
    paths = [p.lstrip("./") for p in PATHY.findall(text)]
    return weights, names, paths


def rank(entries, weights, names, paths):
    n = len(entries) or 1
    df = {}
    lens = {f: 0 for f in FIELD_W}
    for e in entries:
        seen = set()
        for f, toks in e.fields.items():
            lens[f] += len(toks)
            seen.update(toks)
        for t in seen:
            if t in weights:
                df[t] = df.get(t, 0) + 1
    avg = {f: (lens[f] / n) or 1.0 for f in FIELD_W}
    k1, b = 1.4, 0.6
    for e in entries:
        tf = {}
        for f, toks in e.fields.items():
            if not toks:
                continue
            norm = 1 - b + b * len(toks) / avg[f]
            counts = {}
            for t in toks:
                if t in weights:
                    counts[t] = counts.get(t, 0) + 1
            for t, c in counts.items():
                tf[t] = tf.get(t, 0.0) + FIELD_W[f] * c / norm
        s = 0.0
        why = []
        for t, x in tf.items():
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            part = weights[t] * idf * x / (k1 + x)
            s += part
            why.append((part, t))
        if e.name and e.name.lower() in names:
            s *= 1.6
            s += 4.0
        if any(e.path.endswith(p) or p.endswith(e.path) for p in paths):
            s += 3.0
        e.score = s
        e.why = [t for _, t in sorted(why, reverse=True)[:4]]
    return sorted(entries, key=lambda e: -e.score)


def locate(issue, top=6):
    entries = []
    files = list_py()
    for p in files:
        index_file(p, entries)
        if time.time() - T0 > 40:
            break
    weights, names, paths = build_query(issue)
    ranked = [e for e in rank(entries, weights, names, paths) if e.score > 0]
    # file score: best entry plus a decaying share of the next ones
    by_file = {}
    for e in ranked:
        by_file.setdefault(e.path, []).append(e)
    fscore = {p: sum(e.score * (0.5 ** i) for i, e in enumerate(es[:4])) for p, es in by_file.items()}
    forder = sorted(fscore, key=lambda p: -fscore[p])[:top]
    return files, ranked, by_file, forder, weights


def show(issue, top=6, code=3, max_code_lines=45):
    files, ranked, by_file, forder, weights = locate(issue, top)
    out = []
    if not forder:
        print("No match. Search by hand: grep -rin '<word>' --include='*.py' . | grep -v tests/ | head -20")
        return
    out.append(f"Most likely places for this task ({len(files)} source files indexed, best first):")
    for i, p in enumerate(forder, 1):
        es = by_file[p][:3]
        syms = "; ".join(f"{e.qual} L{e.start}-{e.end}" for e in es)
        out.append(f"{i}. {p}: {syms}")
    out.append("")
    out.append("Source of the top matches (line numbers on the left; read more with read_file before editing):")
    shown = 0
    used = set()
    for e in ranked:
        if shown >= code:
            break
        if e.path not in forder[:4] or (e.path, e.start) in used:
            continue
        used.add((e.path, e.start))
        try:
            lines = open(os.path.join(ROOT, e.path), encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        seg = list(range(e.start, min(e.end, len(lines)) + 1))
        hit_words = set(e.why)
        if len(seg) > max_code_lines:
            # keep the header and the lines that mention the matched words, with a little context
            keep = set(seg[:6])
            for ln in seg:
                if set(tokens(lines[ln - 1])) & hit_words:
                    keep.update(range(max(e.start, ln - 2), min(e.end, ln + 2) + 1))
            seg = sorted(keep)[:max_code_lines]
        out.append(f"--- {e.path} :: {e.qual} (lines {e.start}-{e.end}; matched: {', '.join(e.why)})")
        prev = None
        for ln in seg:
            if prev is not None and ln != prev + 1:
                out.append("      ...")
            out.append(f"{ln:5d}  {lines[ln - 1][:160]}")
            prev = ln
        shown += 1
    print("\n".join(out))


def main(argv):
    issue, top = "", 6
    i = 0
    rest = []
    while i < len(argv):
        a = argv[i]
        if a in ("--issue", "--query", "--text", "--q") and i + 1 < len(argv):
            issue += " " + argv[i + 1]
            i += 2
        elif a == "--top" and i + 1 < len(argv):
            try:
                top = max(3, min(10, int(argv[i + 1])))
            except ValueError:
                pass
            i += 2
        else:
            rest.append(a)
            i += 1
    if not issue.strip():   # any other argument shape: treat everything as the description
        issue = " ".join(a for a in rest if not a.startswith("--"))
    if not issue.strip():
        print("usage: locate.py --issue \"<paste the task title and description>\"")
        return
    show(issue, top)


if __name__ == "__main__":
    main(sys.argv[1:])
