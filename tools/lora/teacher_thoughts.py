"""Recover what the kit's converted trajectories leave out, from the source trajectories.

    python -I tools/lora/teacher_thoughts.py --kit data/kit --src data/rebench/trajectories.parquet \
        --out data/lora/thoughts.jsonl [--cache data/rebench/filecache] [--no-native]

The kit's external tiers come from nebius/SWE-rebench-openhands-trajectories (Qwen3-Coder-480B, CC BY 4.0). Per kit
trajectory this writes one line:
  thoughts     the teacher's own text per kit step: the prose in front of each call plus any `think` call before it
               (the kit drops both: `source_visible_prose_characters_omitted`, `planning_calls_dropped`);
  patch_files  the files of the teacher's final patch (build_whole.py --prune tells real edits from scratch files);
  native       {step index: tool response} for read_file / edit_file steps, in the harness's own format;
  failed       step indexes of edits the source reports as failed.

Why `native`: in tiers B and B2 the kit could not rebuild 95% of the file views and edits ("file_not_cached_for_
reconstruction") and kept the OpenHands observation under a `source_observation` key: line-numbered text, whole files
of any length. The harness's read_file returns raw text, at most 150 lines and 10,000 characters per call, with
total_lines / is_truncated; edit_file returns a unified diff. Here each file is fetched from GitHub at the task's base
commit, the teacher's edits are replayed in order, and every rebuilt response is checked against the numbered lines
the teacher saw (a mismatch, e.g. after a shell command changed the file, leaves the kit's response in place and
stops rebuilding that file). Same rules as lora_build_external_A.py in the kit (Dmitrii Gluzdov, Apache 2.0).

Steps are paired in order: source assistant messages with `think` / `task_tracker` skipped are the kit's steps.
"""
import argparse, collections, difflib, hashlib, json, re, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FILES = {"external_A": ["lora_external_A.jsonl"],
         "external_B": [f"lora_external_B.part{i:03d}.jsonl" for i in range(4)],
         "external_B2": [f"lora_external_B2.part{i:03d}.jsonl" for i in range(4)]}
MAPS = {"execute_bash": {"run_command"}, "str_replace_editor": {"read_file", "edit_file", "write_file", "run_command"},
        "finish": {"submit_patch"}}


def clean(s):
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"<function=.*", "", s, flags=re.S)  # a call the source serialised into the prose
    s = re.sub(r"[ \t]+\n", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def fetch(url, cache):
    """Anonymous public download with an on-disk cache; None when the file does not exist at that commit."""
    p = cache / (hashlib.sha256(url.encode()).hexdigest() + ".bin"); miss = p.with_suffix(".missing")
    if p.exists():
        return p.read_bytes()
    if miss.exists():
        return None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=40) as f:
                raw = f.read(5 * 1024 ** 2 + 1)
            if len(raw) > 5 * 1024 ** 2:
                miss.write_text("too large"); return None
            p.write_bytes(raw); return raw
        except urllib.error.HTTPError as e:
            if e.code in (404, 410, 400):
                miss.write_text(str(e.code)); return None
            time.sleep(3 * (attempt + 1))
        except Exception:
            time.sleep(3 * (attempt + 1))
    return None


def numbered(obs):
    return [(int(m.group(1)), m.group(2)) for line in obs.splitlines() if (m := re.match(r"^\s*(\d+)\t(.*)$", line))]


def agrees(obs, content, snippet=False):
    """Every numbered line the teacher saw is that line of `content` (OpenHands also numbers one empty line at EOF).
    The preview after an edit ends with one extra empty numbered line that is not in the file: ignored with snippet."""
    nums = numbered(obs); lines = content.splitlines()
    if snippet and len(nums) > 1 and nums[-1][1] == "":
        nums = nums[:-1]
    if "<response clipped>" in obs and len(nums) > 1:  # a long view is cut mid-line: the last numbered line is partial
        nums = [(n, s.split("<response clipped>")[0]) for n, s in nums]
        last_n, last_s = nums[-1]
        if 0 < last_n <= len(lines) and lines[last_n - 1].startswith(last_s):
            nums = nums[:-1]
    return bool(nums) and all((0 < n <= len(lines) and lines[n - 1] == s) or (n == len(lines) + 1 and s == "" and content.endswith("\n"))
                              for n, s in nums)


def main():
    A = argparse.ArgumentParser()
    A.add_argument("--kit", type=Path, required=True); A.add_argument("--src", type=Path, required=True)
    A.add_argument("--out", type=Path, required=True); A.add_argument("--tiers", default="external_A,external_B,external_B2")
    A.add_argument("--cache", type=Path, default=Path("/tmp/teacher_filecache"))
    A.add_argument("--no-native", action="store_true", help="skip the GitHub fetches and the rebuilt tool responses")
    A.add_argument("--threads", type=int, default=12)
    a = A.parse_args()
    import pyarrow.parquet as pq
    kit = {}
    for tier in a.tiers.split(","):
        for name in FILES[tier]:
            for line in open(a.kit / name, encoding="utf-8"):
                r = json.loads(line); ms = r["messages"]; steps = []
                for i, m in enumerate(ms):
                    if m["role"] == "assistant" and m.get("tool_calls"):
                        obs = ms[i + 1]["content"] if i + 1 < len(ms) and ms[i + 1]["role"] == "tool" else ""
                        steps.append((m["tool_calls"][0]["function"]["name"], "observation_format" in (obs if isinstance(obs, str) else json.dumps(obs))))
                kit[r["id"]] = {"steps": steps, "repo": r["repo"], "commit": r["base_commit"]}
    stats = collections.Counter(); stats["kit trajectories"] = len(kit)
    pf = pq.ParquetFile(a.src); rows = {}
    for g in range(pf.metadata.num_row_groups):
        ids = pf.read_row_group(g, columns=["trajectory_id"]).column(0).to_pylist()
        want = [i for i, t in enumerate(ids) if t in kit and t not in rows]
        if not want:
            continue
        tab = pf.read_row_group(g, columns=["trajectory_id", "trajectory", "model_patch"]).take(want)
        for tid, traj, patch in zip(tab.column(0).to_pylist(), tab.column(1).to_pylist(), tab.column(2).to_pylist()):
            rows[tid] = (traj, patch)
    stats["not in the source file"] = len(kit) - len(rows)

    # pass 1: pair the steps, collect the teacher's text and the editor actions
    paired = {}
    for tid, (traj, patch) in rows.items():
        users = [m["content"] for m in traj if m["role"] == "user"]
        m0 = re.search(r"<uploaded_files>\s*([^<\n]+)", users[0]) if users else None
        root = m0.group(1).strip().rstrip("/") if m0 else "/workspace"
        norm = lambda t, root=root: (t or "").replace(root, "/workspace")  # bound now: each trajectory has its own root
        steps = []; pending = []; ok = True
        for i, m in enumerate(traj):
            if m["role"] != "assistant":
                continue
            calls = m.get("tool_calls") or []
            if len(calls) != 1:
                ok = False; break
            name = calls[0]["function"]["name"]; prose = clean(m.get("content"))
            try:
                args = json.loads(calls[0]["function"]["arguments"])
            except ValueError:
                args = {}
            if name in ("think", "task_tracker"):
                pending += [x for x in (prose, clean(args.get("thought")) if name == "think" else "") if x]
                continue
            obs = norm(traj[i + 1]["content"]) if i + 1 < len(traj) and traj[i + 1]["role"] == "tool" else ""
            steps.append({"src": name, "text": "\n\n".join(x for x in pending + [prose] if x), "args": args, "obs": obs, "norm": norm})
            pending = []
        names = [n for n, _ in kit[tid]["steps"]]
        if not ok or len(steps) != len(names):
            stats["drop: step counts differ"] += 1; continue
        if any(n not in MAPS.get(s["src"], ()) for s, n in zip(steps, names)):
            stats["drop: a paired step calls another tool"] += 1; continue
        paired[tid] = (steps, patch)

    def rel(s):
        p = s["norm"](s["args"].get("path") or "")
        if p == "/workspace":
            return ""
        p = p[len("/workspace/"):] if p.startswith("/workspace/") else p
        return "" if p.startswith("/") or ".." in p.split("/") else p

    # pass 2: fetch every file the teacher viewed or edited (not the ones it created first)
    urls = {}
    if not a.no_native:
        a.cache.mkdir(parents=True, exist_ok=True)
        for tid, (steps, _) in paired.items():
            created = set()
            for s in steps:
                if s["src"] != "str_replace_editor":
                    continue
                p = rel(s); kind = s["args"].get("command")
                if kind == "create":
                    created.add(p)
                elif p and p not in created and kind in ("view", "str_replace") and not s["obs"].startswith("Here's the files and directories"):
                    urls[(tid, p)] = f'https://raw.githubusercontent.com/{kit[tid]["repo"]}/{kit[tid]["commit"]}/{urllib.parse.quote(p)}'
        uniq = sorted(set(urls.values())); t0 = time.time()
        with ThreadPoolExecutor(a.threads) as ex:
            got = dict(zip(uniq, ex.map(lambda u: fetch(u, a.cache), uniq)))
        stats["files fetched"] = sum(v is not None for v in got.values()); stats["files missing"] = sum(v is None for v in got.values())
        print(f"fetched {len(uniq)} urls in {time.time() - t0:.0f}s", flush=True)

    # pass 3: replay
    with a.out.open("w") as out:
        for tid, (steps, patch) in paired.items():
            native = {}; failed = []; files = {}; bad = set()
            for n, s in enumerate(steps):
                if a.no_native or s["src"] != "str_replace_editor":
                    continue
                p = rel(s); kind = s["args"].get("command"); obs = s["obs"]; norm = s["norm"]
                kname, fallback = kit[tid]["steps"][n]
                if not p or obs.startswith("Here's the files and directories"):
                    continue
                if kind == "create":
                    if obs.startswith("File created successfully at:"):
                        files[p] = norm(s["args"].get("file_text") or "")
                    continue
                if p not in files and p not in bad:
                    raw = got.get(urls.get((tid, p)))
                    if raw is None:
                        bad.add(p)
                    else:
                        files[p] = norm(raw.decode("utf8", errors="replace"))
                if kind == "str_replace" and not (obs.startswith("The file ") and "has been edited." in obs):
                    failed.append(n); stats["edits the source reports as failed"] += 1
                    continue
                if p in bad:
                    stats[f"{kname}: left as is (file unavailable or state lost)"] += 1; continue
                cur = files[p]
                if kind == "view" and "cat -n" not in obs:  # a view the source refused (bad range): not a step worth keeping
                    failed.append(n); stats["views the source reports as failed"] += 1
                    continue
                if kind == "view":
                    if not agrees(obs, cur):
                        bad.add(p); stats["read_file: left as is (state mismatch)"] += 1; continue
                    lines = cur.splitlines(); total = len(lines); vr = s["args"].get("view_range") or [1, -1]
                    if len(vr) != 2 or not all(isinstance(x, int) for x in vr):
                        continue
                    start = max(vr[0], 1); end = min(vr[1], total) if vr[1] != -1 else total
                    if start > end:
                        continue
                    sel = min(end, start + 149); snippet = "\n".join(lines[start - 1:sel])
                    native[n] = {"status": "ok", "filepath": p, "content": snippet[:10000], "start_line": start, "end_line": sel,
                                 "total_lines": total, "is_truncated": sel < end or len(snippet) > 10000}
                    stats["read_file: rebuilt"] += 1; stats["read_file: rebuilt, was a fallback"] += fallback
                    stats["read_file: rebuilt, cut by the 150-line window"] += sel < end
                elif kind == "str_replace":
                    old = norm(s["args"].get("old_str") or ""); new = norm(s["args"].get("new_str") or "")
                    if not old or cur.count(old) != 1:
                        bad.add(p); stats["edit_file: left as is (not one exact match)"] += 1; continue
                    nxt = cur.replace(old, new, 1)
                    if not agrees(obs, nxt, snippet=True):
                        bad.add(p); stats["edit_file: left as is (state mismatch)"] += 1; continue
                    files[p] = nxt
                    diff = "".join(difflib.unified_diff(cur.splitlines(keepends=True), nxt.splitlines(keepends=True),
                                                        fromfile=f"a/{p}", tofile=f"b/{p}"))
                    native[n] = {"status": "ok", "filepath": p, "occurrences": 1, "strategy": "exact", "diff": diff[:5000],
                                 "is_truncated": len(diff) > 5000}
                    stats["edit_file: rebuilt"] += 1; stats["edit_file: rebuilt, was a fallback"] += fallback
            th = [s["text"] for s in steps]
            files_in_patch = sorted(set(re.findall(r"^diff --git a/(\S+) b/", patch or "", re.M)))
            out.write(json.dumps({"id": tid, "thoughts": th, "patch_files": files_in_patch, "native": {str(k): v for k, v in native.items()},
                                  "failed": failed, "chars": sum(map(len, th)), "empty": sum(not t for t in th)}) + "\n")
            stats["kept"] += 1; stats["steps"] += len(th); stats["steps with text"] += sum(bool(t) for t in th)
            stats["chars"] += sum(map(len, th))
            stats["fallback read/edit steps in the kit"] += sum(fb for nm, fb in kit[tid]["steps"] if nm in ("read_file", "edit_file"))
    for k, v in sorted(stats.items()):
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
