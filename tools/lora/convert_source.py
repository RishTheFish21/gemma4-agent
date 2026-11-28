"""Teacher trajectories straight from the source, in the harness's tool format, for build_whole.py --records.

    python -I tools/lora/convert_source.py --src data/rebench/trajectories.parquet --tasks data/rebench/tasks \
        --kit data/kit --cache data/rebench/filecache --out data/lora/records.jsonl [--per-issue 1] [--exclude-repos F]

The kit converts 1,567 of the 31,020 resolved runs of nebius/SWE-rebench-openhands-trajectories (Qwen3-Coder-480B,
CC BY 4.0): only runs of at most 40 calls, and it could not rebuild most file views. build_whole.py --prune keeps ~10
steps of a run whatever its length, so the long runs are usable too. This converter follows the kit's rules
(lora_build_external_A.py, Dmitrii Gluzdov, Apache 2.0) with these differences:
  - every file the teacher viewed or edited is fetched from GitHub at the task's base commit and the edits are
    replayed, so read_file / edit_file responses are the harness's own (150-line window, unified diff), each checked
    against the numbered lines the teacher saw; a step that cannot be rebuilt is marked `foreign`;
  - shell commands are written as the teacher typed them (no replay wrapper), with `cd <dir> &&` only when the
    teacher's shell was in another directory;
  - no cap on the number of calls; `think` / `task_tracker` calls become the next step's thought.
One record per run: {"id", "instance", "repo", "base_commit", "messages", "tools", "thoughts", "patch_files",
"native_protected_test_paths", "flags": {step: [..]}, "calls"}. Runs with interactive or state-changing shell use
that the kit also rejects (`export`, installs, background jobs) are still converted: build_whole.py never keeps those
steps, and a file whose state a shell command changed fails the numbered-line check and is marked.
"""
import argparse, collections, difflib, glob, json, re, sys, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from teacher_thoughts import agrees, clean, fetch  # noqa: E402

NATIVE_EDIT = None  # set by load_native_edit(); without it edits are an exact single replacement and refused edits are dropped


def load_native_edit(wheelhouse=None):
    """The harness's own edit matcher (exact -> flexible -> regex): exact results and error texts for edit_file.
    The installed package if there is one; else only its editing modules, read from the wheels in `wheelhouse`
    (importing the packages themselves pulls in the whole harness and its dependencies)."""
    global NATIVE_EDIT
    try:
        from swegemma.edit import apply_replacement
        NATIVE_EDIT = apply_replacement
        return "installed package"
    except Exception:
        pass
    if wheelhouse:
        import tempfile, types, zipfile
        tmp = Path(tempfile.mkdtemp()); got = []
        for pat in ("swegemma-*.whl", "adk_eval_core-*.whl"):
            for whl in sorted(glob.glob(str(Path(wheelhouse) / "**" / pat), recursive=True))[-1:]:
                with zipfile.ZipFile(whl) as z:
                    names = [n for n in z.namelist() if n.startswith(("adk_eval_core/editing/", "adk_eval_core/errors.py", "swegemma/edit.py"))]
                    z.extractall(tmp, names); got.append(Path(whl).name)
        if len(got) == 2:
            for pkg in ("adk_eval_core", "swegemma"):
                m = types.ModuleType(pkg); m.__path__ = [str(tmp / pkg)]; sys.modules[pkg] = m
            from swegemma.edit import apply_replacement
            NATIVE_EDIT = apply_replacement
            return "wheels " + " ".join(got)
    return None

PERMISSIVE = {"MIT License", "Apache License 2.0", 'BSD 3-Clause "New" or "Revised" License', "BSD",
              'BSD 2-Clause "Simplified" License', "ISC License", "The Unlicense", "BSD Zero Clause License",
              "MIT No Attribution", "Python Software Foundation License 2.0", "zlib License"}
SYSTEM = "You are a software engineering agent. Resolve the reported issue with a focused, verified change."
TESTP = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)conftest\.py$")
TRAILER = re.compile(r"\n\[The command completed with exit code -?\d+\.\]\n\[Current working directory: [^\n]+\]\n"
                     r"\[Python interpreter: [^\n]+\]\n\[Command finished with exit code -?\d+\]\s*$")


class Skip(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Skip(why)


def convert(row, meta, files_of):
    """-> record dict. `files_of(path)` returns the base content of a repository file or None."""
    traj = row["trajectory"]
    users = [m["content"] for m in traj if m["role"] == "user"]
    need(len(users) == 1, "extra user messages")
    m0 = re.search(r"<uploaded_files>\s*([^<\n]+)", users[0]); need(m0 is not None, "no workspace root")
    root = m0.group(1).strip().rstrip("/"); need(root.startswith("/workspace/"), "no workspace root")
    norm = lambda t: (t or "").replace("\r\n", "\n").replace(root, "/workspace")

    def rel(p):
        p = norm(p)
        if p == "/workspace":
            return ""
        p = p[len("/workspace/"):] if p.startswith("/workspace/") else p
        need(not p.startswith("/") and ".." not in p.split("/"), "path outside the workspace")
        return p

    events = []; thoughts = []; flags = {}; pending = []; files = {}; bad = set(); cwd = "/workspace"; finished = False; calls = 0

    def emit(name, args, payload, text, *fl):
        cid = f"call_{len(events):03d}"
        events.append(({"role": "assistant", "content": "", "tool_calls": [{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]},
                       {"role": "tool", "tool_call_id": cid, "name": name, "content": json.dumps(payload, ensure_ascii=False)}))
        thoughts.append(text)
        if fl:
            flags[len(events) - 1] = list(fl)

    for i, m in enumerate(traj):
        if m["role"] != "assistant":
            continue
        need(not finished, "assistant turn after finish")
        tc = m.get("tool_calls") or []; need(len(tc) == 1, "not exactly one call in a turn")
        name = tc[0]["function"]["name"]; prose = clean(m.get("content"))
        try:
            a = json.loads(tc[0]["function"]["arguments"])
        except ValueError:
            raise Skip("unparsable arguments")
        if name in ("think", "task_tracker"):
            pending += [x for x in (prose, clean(norm(a.get("thought"))) if name == "think" else "") if x]
            continue
        text = "\n\n".join(x for x in pending + [prose] if x); pending = []
        if name == "finish":
            need(i == len(traj) - 1, "finish is not the last turn")
            patch = row["model_patch"] or ""; need("diff --git " in patch, "empty patch")
            parts = re.split(r"(?m)^(?=diff --git )", patch)
            kept = [p for p in parts if p.startswith("diff --git ") and not TESTP.search(re.match(r"diff --git a/(\S+)", p).group(1))
                    and re.match(r"diff --git a/(\S+)", p).group(1) not in meta["protected"]]
            need(bool(kept), "nothing left of the patch without test files")
            out = "".join(kept)
            emit("submit_patch", {}, {"status": "ok", "patch_size": len(out), "files_changed": len(kept)}, text); finished = True
            continue
        need(i + 1 < len(traj) and traj[i + 1]["role"] == "tool" and traj[i + 1].get("tool_call_id") == tc[0]["id"], "call without its result")
        obs = norm(traj[i + 1]["content"]); calls += 1
        if name == "execute_bash":
            cmd = a.get("command")
            if not (isinstance(cmd, str) and cmd.strip()) or a.get("is_input"):  # input to a hung process: never a step to keep
                emit("run_command", {"command": norm(cmd if isinstance(cmd, str) else "")}, {"status": "error", "error_message": obs[:300]}, text, "failed")
                continue
            cmd = norm(cmd)
            codes = re.findall(r"\[(?:Command finished with exit code |The command completed with exit code )(-?\d+)\.?\]", obs)
            wd = re.search(r"\[Current working directory: ([^\]\n]+)\]", obs); tr = TRAILER.search(obs)
            fl = []
            if not codes or len(set(codes)) != 1 or codes[0] == "-1" or wd is None or tr is None:
                emit("run_command", {"command": cmd}, {"status": "ok", "stdout": obs[:5000], "stderr": "", "exit_code": 0}, text, "foreign")
                continue
            here = cwd; cwd = norm(wd.group(1))
            if re.search(r"(?m)^\s*(?:export\s|source\s|\.\s|[A-Za-z_][A-Za-z_0-9]*=)", cmd) or re.search(r"(?<!&)&\s*(?:$|\n)", cmd):
                fl.append("stateful")
            if re.search(r"(?:^|[;&|\n])\s*(?:conda\s+activate|pip(?:3)?\s+install|python(?:3)?\s+-m\s+pip\s+install|curl\s|wget\s|git\s+(?:clone|push|fetch|pull))\b", cmd):
                fl.append("online")
            shown = re.sub(r"^\s*cd /workspace\s*(?:&&|;)\s*", "", cmd)
            if here != "/workspace" and here.startswith("/workspace/") and not re.match(r"\s*cd\s+/workspace", cmd):
                shown = f"cd {here[len('/workspace/'):]} && {shown}"
            stdout = obs[:tr.start()].rstrip("\n"); stdout = (stdout + "\n" if stdout else "")[:5000]; code = int(codes[0])
            payload = {"status": "ok", "stdout": stdout, "stderr": "", "exit_code": 0} if code == 0 else \
                {"status": "error", "error_type": "CommandError", "error_message": stdout, "details": {"stdout": stdout, "stderr": "", "exit_code": code}}
            emit("run_command", {"command": shown}, payload, text, *fl)
            continue
        need(name == "str_replace_editor", "unknown tool " + name)
        kind = a.get("command"); need(kind in ("view", "create", "str_replace"), "editor " + str(kind))
        p = rel(a.get("path") or "")
        if kind == "view" and obs.startswith("Here's the files and directories up to 2 levels deep in "):
            paths = sorted({ln.rstrip("/") for ln in obs.splitlines()[1:] if ln.startswith("/workspace")})
            depth = 1 if a["path"].rstrip("/") == "/workspace" else 2  # the source's outer /workspace holds the one repository
            cmd = f"find {'/workspace' + ('/' + p if p else '')} -maxdepth {depth} -not -path '*/.*' -print | LC_ALL=C sort"
            emit("run_command", {"command": cmd}, {"status": "ok", "stdout": ("\n".join(paths) + "\n")[:5000], "stderr": "", "exit_code": 0}, text, "listing")
            continue
        need(bool(p), "editor on the workspace root")
        if kind == "create":
            body = norm(a.get("file_text") or ""); okc = obs.startswith("File created successfully at:")
            if okc:
                files[p] = body
            emit("write_file", {"filepath": p, "content": body}, {"status": "ok", "filepath": p, "size": len(body)}, text, *([] if okc else ["failed"]))
            continue
        if p not in files and p not in bad:
            raw = files_of(p)
            if raw is None:
                bad.add(p)
            else:
                files[p] = norm(raw)
        if kind == "view":
            vr = a.get("view_range"); args = {"filepath": p}
            if vr and len(vr) == 2 and all(isinstance(x, int) for x in vr):
                args["start_line"] = max(vr[0], 1)
                if vr[1] != -1:
                    args["end_line"] = vr[1]
            if "cat -n" not in obs:
                if p not in files and "does not exist" in obs[:400]:
                    emit("read_file", args, {"status": "error", "error_type": "FileReadError",
                                             "error_message": f"Source path /workspace/{p} not found in sandbox @@SANDBOX_ID@@"}, text, "missing")
                    continue
                emit("read_file", args, {"status": "error", "error_message": obs[:300]}, text, "failed"); continue
            if p in bad or not agrees(obs, files[p]):
                bad.add(p); emit("read_file", args, {"status": "ok", "source_observation": obs[:10000]}, text, "foreign"); continue
            lines = files[p].splitlines(); total = len(lines); start = args.get("start_line", 1); end = min(args.get("end_line", total), total)
            if start > end:
                emit("read_file", args, {"status": "error", "error_message": "empty range"}, text, "failed"); continue
            if "end_line" in args:
                args["end_line"] = end
            sel = min(end, start + 149); snippet = "\n".join(lines[start - 1:sel])
            emit("read_file", args, {"status": "ok", "filepath": p, "content": snippet[:10000], "start_line": start, "end_line": sel,
                                     "total_lines": total, "is_truncated": sel < end or len(snippet) > 10000}, text)
            continue
        old = norm(a.get("old_str") or ""); new = norm(a.get("new_str") or ""); args = {"filepath": p, "old_string": old, "new_string": new}
        if not (obs.startswith("The file ") and "has been edited." in obs):
            if NATIVE_EDIT is not None and p in files and p not in bad and old:
                try:
                    NATIVE_EDIT(files[p], old, new, filepath=p)
                except ValueError as err:
                    emit("edit_file", args, {"status": "error", "error_type": "FileEditError", "error_message": str(err)}, text, "refused")
                    continue
            emit("edit_file", args, {"status": "error", "error_message": obs[:300]}, text, "failed"); continue
        if p in bad or not old or files[p].count(old) != 1 or not agrees(obs, files[p].replace(old, new, 1), snippet=True):
            bad.add(p); emit("edit_file", args, {"status": "ok", "source_observation": obs[:5000]}, text, "foreign"); continue
        cur = files[p]; nxt = cur.replace(old, new, 1)
        diff = "".join(difflib.unified_diff(cur.splitlines(keepends=True), nxt.splitlines(keepends=True), fromfile=f"a/{p}", tofile=f"b/{p}"))
        occ, strat = 1, "exact"
        if NATIVE_EDIT is not None:
            try:
                res = NATIVE_EDIT(cur, old, new, filepath=p)
            except ValueError:
                res = None
            if res is None or res.new_content != nxt:  # the harness would not have made this edit
                bad.add(p); emit("edit_file", args, {"status": "ok", "source_observation": obs[:5000]}, text, "foreign"); continue
            occ, strat, diff = res.occurrences, res.strategy, res.diff
        files[p] = nxt
        emit("edit_file", args, {"status": "ok", "filepath": p, "occurrences": occ, "strategy": strat, "diff": diff[:5000], "is_truncated": len(diff) > 5000}, text)
    need(finished and not pending, "no final submit")
    user = (f'You are evaluating a software engineering task for repository {meta["repo"]}.\n\nProblem Statement:\n{meta["problem_statement"]}\n\n'
            "## Task Budget (Session terminates when any budget is exhausted)\n")
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    for am, tm in events:
        msgs += [am, tm]
    return {"id": row["trajectory_id"], "instance": row["instance_id"], "repo": meta["repo"], "base_commit": meta["base_commit"],
            "messages": msgs, "thoughts": thoughts, "flags": {str(k): v for k, v in flags.items()}, "calls": calls,
            "patch_files": sorted(set(re.findall(r"^diff --git a/(\S+) b/", row["model_patch"] or "", re.M))),
            "patch_new": sorted(set(re.findall(r"^diff --git a/(\S+) b/\S+\nnew file mode", row["model_patch"] or "", re.M))),
            "native_protected_test_paths": sorted(meta["protected"]), "gold_files": meta["gold_files"]}


def main():
    A = argparse.ArgumentParser()
    A.add_argument("--src", type=Path, required=True); A.add_argument("--tasks", type=Path, required=True)
    A.add_argument("--kit", type=Path, required=True, help="for the tool declarations and the public-task overlap list")
    A.add_argument("--cache", type=Path, required=True); A.add_argument("--out", type=Path, required=True)
    A.add_argument("--exclude-repos", type=Path); A.add_argument("--per-issue", type=int, default=1)
    A.add_argument("--limit", type=int, default=0, help="issues (0 = all)"); A.add_argument("--only-ids", type=Path, help="JSON list of trajectory ids")
    A.add_argument("--threads", type=int, default=12)
    A.add_argument("--wheelhouse", type=Path, help="directory holding the harness wheels (swegemma, adk_eval_core), searched "
                   "recursively: where the harness is not installed, its edit matcher is read from them. Given and not found = error")
    A.add_argument("--spare", type=int, default=2, help="further attempts per issue to try when a shorter one cannot be converted")
    a = A.parse_args()
    how = load_native_edit(a.wheelhouse)
    if a.wheelhouse and how is None:
        raise SystemExit(f"--wheelhouse {a.wheelhouse}: harness wheels not found")
    print("edit matcher:", how or "none (exact single replacement; refused edits dropped)", flush=True)
    import pyarrow.parquet as pq
    tools = json.loads(open(a.kit / "lora_external_A.jsonl").readline())["tools"]
    banned = set(json.loads(a.exclude_repos.read_text())) if a.exclude_repos else set()
    only = set(json.loads(a.only_ids.read_text())) if a.only_ids else None
    meta = {}
    for f in sorted(glob.glob(str(a.tasks / "test-*.parquet"))):
        for r in pq.read_table(f, columns=["instance_id", "repo", "base_commit", "problem_statement", "license_name", "test_patch", "patch"]).to_pylist():
            r["protected"] = set(re.findall(r"^diff --git a/(\S+) b/", r.pop("test_patch") or "", re.M))
            r["gold_files"] = sorted(set(re.findall(r"^diff --git a/(\S+) b/", r.pop("patch") or "", re.M))); meta[r["instance_id"]] = r
    stats = collections.Counter()
    # choose runs: resolved, submitted, permissive, outside the evaluation repositories; per issue the shortest runs
    head = pq.read_table(a.src, columns=["trajectory_id", "instance_id", "repo", "resolved", "exit_status"]).to_pylist()
    by_issue = collections.defaultdict(list)
    for n, r in enumerate(head):
        stats["source runs"] += 1
        if r["resolved"] != 1 or r["exit_status"] != "submit":
            continue
        stats["resolved and submitted"] += 1
        m = meta.get(r["instance_id"])
        if m is None or m["license_name"] not in PERMISSIVE or m["repo"].lower() != r["repo"].lower():
            stats["skip: no task metadata or no permissive licence"] += 1; continue
        if m["repo"].lower() in banned:
            stats["skip: evaluation repository"] += 1; continue
        if only is not None and r["trajectory_id"] not in only:
            continue
        by_issue[r["instance_id"]].append(n)
    issues = sorted(by_issue)[:a.limit or None]
    wanted = {n for i in issues for n in by_issue[i]}
    stats["issues"] = len(issues); stats["candidate runs"] = len(wanted)
    pf = pq.ParquetFile(a.src); rows = {}; base = 0
    for g in range(pf.metadata.num_row_groups):
        k = pf.metadata.row_group(g).num_rows; idx = [n - base for n in sorted(wanted) if base <= n < base + k]
        if idx:
            tab = pf.read_row_group(g, columns=["trajectory_id", "instance_id", "repo", "trajectory", "model_patch"]).take(idx)
            for r in tab.to_pylist():
                rows[r["trajectory_id"]] = r
        base += k
    # rank a run by its number of acting calls, keep the --per-issue shortest of each issue
    def acting(r):
        return sum(1 for m in r["trajectory"] for c in (m.get("tool_calls") or []) if c["function"]["name"] not in ("think", "task_tracker", "finish"))
    chosen = []; rank = {}
    for i in issues:
        rs = sorted((rows[head[n]["trajectory_id"]] for n in by_issue[i]), key=acting)
        rs = rs[:a.per_issue + a.spare] if only is None else rs
        for k, r in enumerate(rs):
            rank[r["trajectory_id"]] = k
        chosen += rs
    stats["runs considered"] = len(chosen)
    # fetch the files those runs view or edit
    a.cache.mkdir(parents=True, exist_ok=True); urls = {}
    for r in chosen:
        m = meta[r["instance_id"]]; users = [x["content"] for x in r["trajectory"] if x["role"] == "user"]
        m0 = re.search(r"<uploaded_files>\s*([^<\n]+)", users[0]) if users else None
        root = m0.group(1).strip().rstrip("/") if m0 else "/workspace"; created = set()
        for x in r["trajectory"]:
            for c in x.get("tool_calls") or []:
                if c["function"]["name"] != "str_replace_editor":
                    continue
                try:
                    aa = json.loads(c["function"]["arguments"])
                except ValueError:
                    continue
                p = (aa.get("path") or "").replace(root, "/workspace")
                p = p[len("/workspace/"):] if p.startswith("/workspace/") else ""
                if aa.get("command") == "create":
                    created.add(p)
                elif p and p not in created and aa.get("command") in ("view", "str_replace") and "." in p.split("/")[-1]:
                    urls[(r["trajectory_id"], p)] = f'https://raw.githubusercontent.com/{m["repo"]}/{m["base_commit"]}/{urllib.parse.quote(p)}'
    uniq = sorted(set(urls.values()))
    with ThreadPoolExecutor(a.threads) as ex:
        got = dict(zip(uniq, ex.map(lambda u: fetch(u, a.cache), uniq)))
    stats["files fetched"] = sum(v is not None for v in got.values()); stats["files missing"] = sum(v is None for v in got.values())
    done = collections.Counter()
    with a.out.open("w") as out:
        for r in chosen:  # an issue's runs are adjacent, shortest first
            if only is None and done[r["instance_id"]] >= a.per_issue:
                continue
            def files_of(p, r=r):
                raw = got.get(urls.get((r["trajectory_id"], p)))
                return None if raw is None else raw.decode("utf8", errors="replace")
            try:
                rec = convert(r, meta[r["instance_id"]], files_of)
            except Skip as e:
                stats["skip: " + str(e)[:40]] += 1; continue
            rec["tools"] = tools; done[r["instance_id"]] += 1
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            stats["converted"] += 1; stats["steps"] += len(rec["thoughts"]); stats["converted from a spare attempt"] += rank[r["trajectory_id"]] >= a.per_issue
            for fl in rec["flags"].values():
                for x in fl:
                    stats["steps flagged " + x] += 1
    for k, v in sorted(stats.items()):
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
