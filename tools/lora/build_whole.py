"""Whole-trajectory training rows from the kit's teacher trajectories, rendered with thinking OFF.

    python build_whole.py --tok <dir with tokenizer.json, tokenizer_config.json, chat_template.jinja> --kit <kit dir>
        --out data/lora/whole_off.jsonl [--tiers external_A,external_B,external_B2] [--limit N] [--finish "text"]

Why: with thinking on, the chat template appends `<|channel>thought\n` after every tool response, and a turn with an
empty thought is rendered into the history without that marker, so each step needs its own full prefix (the kit's
per-step rows: ~15k context tokens per step, ~380M tokens for tier B). With `enable_thinking=False` the template adds
nothing after a tool response, so the prompt of step k is exactly a prefix of the rendered history and one pass over
the trajectory trains every step (~27k tokens per trajectory, ~20M tokens for tier B). The served bundle must then
use `thinking_budget: 0` (the harness turns that into `enable_thinking: false`).

Each row: {"id", "issue", "repo", "tier", "ids": [...], "spans": [[start, end), ...]} — loss on the spans only: every
model action from `<|tool_call>` through the `<|tool_response>` that ends generation.

Checks per trajectory (a failure drops the trajectory and is counted):
  - rendering the kit's messages with thinking ON reproduces the kit's own `rendered_history` (so this renderer and
    the kit's agree, and through the kit's native tier, the served format);
  - for every step, the thinking-OFF generation prompt is a token-exact prefix of the full thinking-OFF render and the
    next token is `<|tool_call>`;
  - one span per assistant tool call.
With --tail and --trees the kit's shortened task prompt is replaced by the harness's own: the kit's converted prompts
end with one line of instructions, while the real prompt has the `## Instructions` block, the code-graph tool notes
and a 3-level directory tree (prompt_tail.py takes the wording from the installed harness, fetch_trees.py and
harness_tree.py rebuild the tree from the repository snapshot). The renderer check above runs on the kit's original
messages first.
`served_history` follows lora_build_external_A.py in the kit (Dmitrii Gluzdov, Apache 2.0).
"""
import argparse, collections, copy, hashlib, json, re
from pathlib import Path

FILES = {"external_A": ["lora_external_A.jsonl"],
         "external_B": [f"lora_external_B.part{i:03d}.jsonl" for i in range(4)],
         "external_B2": [f"lora_external_B2.part{i:03d}.jsonl" for i in range(4)]}


def served_history(messages):
    out = copy.deepcopy(messages)
    for m in out:
        for c in m.get("tool_calls") or []:
            a = c["function"]["arguments"]
            if isinstance(a, str):
                c["function"]["arguments"] = json.loads(a)
        if m["role"] == "assistant":
            m.pop("reasoning_content", None); m.pop("reasoning", None)
        if isinstance(m.get("content"), str):
            m["content"] = [{"type": "text", "text": m["content"]}]
    return out


def main():
    A = argparse.ArgumentParser()
    A.add_argument("--tok", type=Path, required=True); A.add_argument("--kit", type=Path, required=True)
    A.add_argument("--out", type=Path, required=True); A.add_argument("--tiers", default="external_A,external_B,external_B2")
    A.add_argument("--limit", type=int, default=0, help="trajectories per tier (0 = all)")
    A.add_argument("--finish", default="", help="closing assistant text appended after the last tool response (trained too)")
    A.add_argument("--tail", type=Path, help="prompt_tail.json: rebuild the task prompt in the harness's format")
    A.add_argument("--trees", type=Path, help="directory of fetch_trees.py listings (needed with --tail)")
    A.add_argument("--tree-text", type=Path, help='{"owner/name@sha": tree}: trees already rendered by harness_tree, used '
                   "instead of --trees (small enough to travel inside a Kaggle notebook's source)")
    A.add_argument("--graph", choices=["with_graph", "no_graph"], default="with_graph")
    A.add_argument("--drop-tools", default="", help="comma list of tool names left out of the declarations (the served bundle must match)")
    A.add_argument("--meta", type=Path, help="teacher_thoughts.py output (per trajectory: the teacher's text per step and "
                   "the files of its final patch); needed by --think and --prune")
    A.add_argument("--think", action="store_true", help="render with thinking ON and the teacher's own text as each step's "
                   "thought (kept in the history, as the harness does with include_thoughts: true)")
    A.add_argument("--records", type=Path, action="append", default=[], help="convert_source.py output: trajectories converted "
                   "from the source in the harness's format (their own thoughts / patch files / step flags); read as tier "
                   "`source`, in addition to --tiers (use --tiers '' for these alone)")
    A.add_argument("--fit", type=int, default=0, help="--prune: a row longer than this many tokens is trimmed again with `min`, "
                   "and left out if it still does not fit (the scorer rewrites the history at 14,336 prompt tokens)")
    A.add_argument("--max-edits", type=int, default=8, help="--prune: a run that needed more edits than this is left out")
    A.add_argument("--keep-foreign", action="store_true", help="--prune: keep rows whose kept file views/edits could not be "
                   "rebuilt in the harness's own format, or whose edit replaces text no kept step showed (tp1 was built so)")
    A.add_argument("--system-suffix", default='\n\n\nYou are an agent. Your internal name is "swe_agent".',
                   help="what the agent framework appends to the bundle's system prompt in every served request "
                        "(with it the rendered prompts have exactly the server's prompt_tokens; '' = off)")
    A.add_argument("--calls", type=int, help="tool-call allowance shown in the task prompt (the serving bundle's "
                   "max_tool_calls) instead of the 40 the rows were first written for")
    A.add_argument("--system-file", type=Path, help="system prompt of the bundle the adapter will be served with (its "
                   "prompts/system.md), instead of the rows' own one-line prompt")
    A.add_argument("--sandbox-paths", action="store_true", help="--prune: command output shows the harness's real workspace "
                   "path (/tmp/swegemma_sandbox_<id>_<8 chars>/workspace) where the teacher's shows /workspace")
    A.add_argument("--loss", choices=["all", "edit-phase"], default="all", help="edit-phase: only the calls from the first "
                   "edit on are targets (edits, re-reads, test runs, submit, closing text); the steps before stay as context")
    A.add_argument("--prune", choices=["min", "ctx", "ctx+test", "flow"], help="keep only the steps that lead to the teacher's real "
                   "edits (see prune_steps) and write shell commands without the kit's replay wrapper")
    A.add_argument("--think-style", choices=["teacher", "plan"], default="teacher", help="--think with --prune: plan = the "
                   "thought of an edit states the change itself (the changed lines of its diff, old then new) after the "
                   "teacher's own sentence of intent; other steps keep only that sentence. The teacher's full text "
                   "reacts to steps the trimming removed")
    A.add_argument("--thought-cap", type=int, default=1200, help="characters kept per thought (cut at a line end)")
    A.add_argument("--thought-filler", default="Continue.", help="thought for a step the teacher wrote nothing for: the "
                   "template drops an empty thought from the history, which would break the one-pass prefix property")
    A.add_argument("--check-steps", type=int, default=4, help="steps per trajectory whose prompt is re-rendered and compared (0 = all)")
    a = A.parse_args()
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(a.tok, local_files_only=True)
    T = {t: tok.convert_tokens_to_ids(t) for t in ("<|tool_call>", "<tool_call|>", "<|tool_response>", "<tool_response|>", "<turn|>")}
    assert all(isinstance(v, int) and v != tok.unk_token_id for v in T.values()), T
    enc = lambda s: tok.encode(s, add_special_tokens=False)
    render = lambda msgs, tools, gen, think: tok.apply_chat_template(msgs, tools=tools, add_generation_prompt=gen, tokenize=False, enable_thinking=think)
    stats = collections.Counter(); a.out.parent.mkdir(parents=True, exist_ok=True)
    thoughts = {}; patch_files = {}; native = {}; failed = {}; flagged = {}
    assert a.meta or a.records or not (a.think or a.prune), "--think and --prune need --meta (or --records)"
    if a.meta:
        for line in a.meta.open():
            r = json.loads(line); thoughts[r["id"]] = r["thoughts"]; patch_files[r["id"]] = r.get("patch_files")
            native[r["id"]] = {int(k): v for k, v in (r.get("native") or {}).items()}; failed[r["id"]] = set(r.get("failed") or [])
    if a.think:
        MARK = enc("<|channel>thought\n"); CH = tok.convert_tokens_to_ids("<|channel>")
        assert MARK[0] == CH and len(MARK) >= 2, MARK

    def capped(t):
        t = t.strip()
        if len(t) > a.thought_cap:
            cut = t.rfind("\n", 0, a.thought_cap)
            t = t[:cut if cut > a.thought_cap // 2 else a.thought_cap].rstrip()
        return t or a.thought_filler
    tail = json.loads(a.tail.read_text()) if a.tail else None
    if tail and a.calls:
        for g in ("with_graph", "no_graph"):
            assert tail[g].count("- Tool calls allowance: 40 calls") == 1
            tail[g] = tail[g].replace("- Tool calls allowance: 40 calls", f"- Tool calls allowance: {a.calls} calls")
    tree_text = json.loads(a.tree_text.read_text()) if a.tree_text else None
    if tail and tree_text is None:
        import sys
        sys.path.insert(0, str(Path(__file__).parent))
        from harness_tree import tree as harness_tree
    import re
    WRAP = re.compile(r'^__public_sft_output="\$\(cd /workspace && \(\n(.*)\n\) 2>&1\)"\n__public_sft_exit=\$\?\n'
                      r'printf \'%s\' "\$__public_sft_output"\nexit "\$__public_sft_exit"$', re.S)
    TESTP = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)conftest\.py$")
    SEARCH = re.compile(r"\s*(grep|rg|find|git grep)\b"); VIEW = re.compile(r"\s*(grep|rg|git grep|sed -n|cat|head|tail)\b")
    RUNTEST = re.compile(r"pytest|unittest|tox\b|nosetests")

    SBX = re.compile(r"(?<![\w/.\-])/workspace(?![\w.\-])")

    def sandboxed(rec_id, name, obs):
        """The harness runs commands in /tmp/swegemma_sandbox_<id>_<mkdtemp suffix>/workspace and maps /workspace in the
        command to it, so real output shows that path; a read of a missing file names the sandbox id."""
        h = hashlib.sha1(rec_id.encode()).hexdigest(); sid = h[:8] + "-" + h[8:11]
        obs = obs.replace("@@SANDBOX_ID@@", sid)
        if name != "run_command" or "/workspace" not in obs:
            return obs
        abc = "abcdefghijklmnopqrstuvwxyz0123456789_"
        root = f"/tmp/swegemma_sandbox_{sid}_" + "".join(abc[int(h[12 + 2 * i:14 + 2 * i], 16) % len(abc)] for i in range(8)) + "/workspace"
        try:
            d = json.loads(obs)
        except ValueError:
            return obs
        fix = lambda v: SBX.sub(root, v)[:5000] if isinstance(v, str) else v
        for k in ("stdout", "stderr", "error_message"):
            if k in d:
                d[k] = fix(d[k])
        if isinstance(d.get("details"), dict):
            for k in ("stdout", "stderr"):
                if k in d["details"]:
                    d["details"][k] = fix(d["details"][k])
        return json.dumps(d, ensure_ascii=False)

    INTENT = re.compile(r"^(?:(?:Great|Perfect|Good|Excellent|OK|Okay)[!.,]\s*)?(Now|Let me|Let's|Next|I'll|I will|I need to|I should|First|Then|Finally|Also)\b")
    GONE = re.compile(r"reproduc|script|again|earlier|above|previous|as (?:I|we) saw|test_fix|verify_|debug_", re.I)

    def plan_thought(s, text, tier):
        """A thought that stands on what the trimmed row still shows: the teacher's own sentence of intent for this step
        (its last "Let me…/Now…" sentence, unless it points at something that was cut), and for an edit the change
        itself, old lines then new lines, taken from the edit's diff."""
        intent = ""
        for part in reversed(re.split(r"(?<=[.!?:])\s+|\n+", (text or "").strip())):
            part = part.strip().lstrip("#*- ").strip()
            if 12 <= len(part) <= 240 and INTENT.match(part) and not GONE.search(part):
                intent = re.sub(r"^(?:Great|Perfect|Good|Excellent|OK|Okay)[!.,]\s*", "", part); break
        stats[tier + " plan: steps with the teacher's intent"] += bool(intent)
        name = s["name"]; path = s["path"]
        if name == "edit_file" and not s["obs"].startswith('{"status": "error"'):
            try:
                diff = json.loads(s["obs"]).get("diff") or ""
            except ValueError:
                diff = ""
            lines = [ln for ln in diff.split("\n") if ln[:1] in "+-" and not ln.startswith(("---", "+++")) and ln[1:].strip()]
            if lines:
                body = lines[:30]; text_ = "\n".join(body)
                if len(text_) > 1400:
                    text_ = text_[:1400].rsplit("\n", 1)[0]; body = None
                more = "\n..." if body is None or len(lines) > 30 else ""
                stats[tier + " plan: edits with the change stated"] += 1
                return (intent + "\n" if intent else "") + f"Change in `{path}`:\n" + text_ + more
            return intent or f"Edit `{path}`."
        if name == "submit_patch":  # the teacher's closing words sum up work the row no longer shows
            return "The change is in place. Submit the patch."
        if intent:
            return intent
        if name == "edit_file":
            return f"Edit `{path}`."
        if name == "write_file":
            return f"Create `{path}`."
        if name == "read_file":
            rng = s["args"].get("start_line"), s["args"].get("end_line")
            return f"Read `{path}`" + (f" from line {rng[0]}" if rng[0] else "") + (f" to line {rng[1]}" if rng[1] else "") + "."
        if name == "submit_patch":
            return "The change is in place. Submit the patch."
        if RUNTEST.search(s["cmd"]):
            return "Run the tests that cover the change."
        if SEARCH.match(s["cmd"]):
            return "Search the repository for the code involved."
        return "Run a command to check."

    def prune_steps(rec, msgs, th, tier, mode=None):
        """The teacher (a 480B model with a long context) explores for ~16 calls before its first edit; the scorer
        rewrites the history at 14,336 prompt tokens, after which E4B almost never resolves a task. Keep, in order:
          - every edit_file / write_file on a file of the teacher's final patch (test files and scratch files excluded);
          - min: reads of those files before their last edit, and for each the last search whose output names it;
          - ctx: also short (<= 2,500 chars) reads and read-only shell views of other files before the last edit;
          - ctx+test: also the last short test run after the last edit, when the teacher changed no test file;
          - submit_patch.
        Steps that mention a scratch file (the teacher's reproduce/verify scripts) are never kept: their effects are
        gone once the write_file that made them is dropped. Kept shell commands lose the kit's replay wrapper and a
        leading `cd /workspace &&` (the harness already runs commands in the repository root)."""
        mode = mode or a.prune
        files = patch_files.get(rec["id"])
        idx = [k for k, m in enumerate(msgs) if m["role"] == "assistant"]
        if files is None or any(len(msgs[k].get("tool_calls") or []) != 1 or k + 1 >= len(msgs) or msgs[k + 1]["role"] != "tool" for k in idx):
            stats[tier + " drop: cannot prune (no patch files or unpaired steps)"] += 1; return None
        prot = set(rec.get("native_protected_test_paths") or [])
        steps = []
        for k in idx:
            f = msgs[k]["tool_calls"][0]["function"]; args = f["arguments"]
            cmd = args.get("command") or ""; m = WRAP.match(cmd)
            if m:
                cmd = m.group(1)
            cmd = re.sub(r"^\s*cd /workspace\s*&&\s*", "", cmd)
            obs = msgs[k + 1]["content"]
            obs = obs if isinstance(obs, str) else (obs[0]["text"] if obs and isinstance(obs[0], dict) and "text" in obs[0] else json.dumps(obs))
            nat = native.get(rec["id"], {}).get(len(steps))
            if nat is not None:
                obs = json.dumps(nat, ensure_ascii=False); stats[tier + " responses rebuilt in the harness format"] += 1
            elif '"budget_warning"' in obs:  # counts calls of the untrimmed run
                try:
                    d = json.loads(obs); d.pop("budget_warning", None); obs = json.dumps(d, ensure_ascii=False)
                except ValueError:
                    pass
            fl = flagged.get(rec["id"], {}).get(len(steps), ())
            if a.sandbox_paths:
                obs = sandboxed(rec["id"], f["name"], obs)
            steps.append({"fl": set(fl), "k": k, "name": f["name"], "path": re.sub(r"^/workspace/", "", args.get("filepath") or ""), "cmd": cmd, "obs": obs,
                          "args": args, "foreign": '"observation_format"' in obs or "foreign" in fl,
                          "failed": len(steps) in failed.get(rec["id"], ()) or bool({"failed", "stateful", "online"} & set(fl))})
        # a file the teacher created counts as part of the fix only if the reference fix has that file too: runs often
        # leave their reproduce/verify scripts in the final patch
        gold = rec.get("gold_files")
        made = {s["path"] for s in steps if s["name"] == "write_file"}
        new = made | set(rec.get("patch_new") or [])  # also files a shell command left behind
        targets = {p for p in files if not TESTP.search(p) and p not in prot and not (gold is not None and p in new and p not in gold)}
        scratch = {s["path"] for s in steps if s["name"] == "write_file" and s["path"] not in targets}
        names = {p.split("/")[-1] for p in scratch if p}
        dirty = lambda s: any(b in s["cmd"] or b in s["obs"] for b in names)
        err = lambda s: s["obs"].startswith('{"status": "error"')
        edits = [n for n, s in enumerate(steps) if s["name"] in ("edit_file", "write_file") and s["path"] in targets and not s["failed"] and not err(s)]
        if not edits or steps[-1]["name"] != "submit_patch":
            stats[tier + " drop: no edit on a file of the final patch"] += 1; return None
        if not a.keep_foreign and targets - {steps[n]["path"] for n in edits}:
            # e.g. changed with sed or a script: the kept edits would be only part of the teacher's fix
            stats[tier + " drop: a file of the final patch was changed outside edit_file"] += 1; return None
        if not a.keep_foreign and len(edits) > a.max_edits:
            stats[tier + f" drop: more than {a.max_edits} edits"] += 1; return None
        last = edits[-1]; keep = set(edits) | {len(steps) - 1}
        keep |= {n for n, s in enumerate(steps) if s["name"] == "read_file" and s["path"] in targets and n < last}
        # a whole-file view of a long file (the tool returns up to 10,000 characters) is dropped when the teacher went on
        # to read line ranges of the same file before editing it: the ranges carry what the edit needs
        for n in sorted(keep):
            s = steps[n]
            if s["name"] == "read_file" and len(s["obs"]) > 6000 and "start_line" not in s["args"] and "end_line" not in s["args"]:
                first_edit = next((e for e in edits if steps[e]["path"] == s["path"]), last)
                if any(m != n and m in keep and steps[m]["name"] == "read_file" and steps[m]["path"] == s["path"] and m < first_edit
                       and ("start_line" in steps[m]["args"] or "end_line" in steps[m]["args"]) for m in range(n + 1, first_edit)):
                    keep.discard(n); stats[tier + " whole-file views dropped"] += 1
        for t in targets:
            first = next((n for n, s in enumerate(steps) if s["path"] == t), None)
            loc = [n for n in range(first or 0) if steps[n]["name"] == "run_command" and SEARCH.match(steps[n]["cmd"])
                   and t in steps[n]["obs"] and not dirty(steps[n]) and len(steps[n]["obs"]) < 4000]
            keep |= set(loc[-1:])
        if mode in ("ctx", "ctx+test"):
            for n, s in enumerate(steps):
                if n < 2 or n >= last or n in keep or dirty(s) or len(s["obs"]) > 2500:
                    continue
                if (s["name"] == "read_file" and not TESTP.search(s["path"]) and not s["path"].lower().startswith("readme")) or \
                        (s["name"] == "run_command" and VIEW.match(s["cmd"])):
                    keep.add(n)
        if mode == "ctx+test" and not any(s["name"] in ("edit_file", "write_file") and TESTP.search(s["path"]) and s["path"] not in scratch for s in steps):
            runs = [n for n in range(last + 1, len(steps)) if steps[n]["name"] == "run_command" and RUNTEST.search(steps[n]["cmd"])
                    and not dirty(steps[n]) and len(steps[n]["obs"]) <= 3000]
            keep |= set(runs[-1:])
        if mode == "flow":
            # the teacher's own verification and its own misses, so that an error is something the model has seen answered:
            if not any(s["name"] in ("edit_file", "write_file") and TESTP.search(s["path"]) and s["path"] not in scratch for s in steps):
                runs = [n for n in range(last + 1, len(steps)) if steps[n]["name"] == "run_command" and RUNTEST.search(steps[n]["cmd"])
                        and not dirty(steps[n]) and not steps[n]["failed"]]
                # the last test run after the last edit, if it passed (the harness cuts its output at 5,000 characters);
                # a run that ends red right before submit is not something to teach
                keep |= {n for n in runs[-1:] if not err(steps[n])}
                mid = [n for n in range(edits[0] + 1, last) if steps[n]["name"] == "run_command" and RUNTEST.search(steps[n]["cmd"])
                       and err(steps[n]) and not dirty(steps[n]) and len(steps[n]["obs"]) <= 3000]
                keep |= set(mid[-2:])  # a failing run between two edits
            base = set(keep); refused = []; missed = []
            for n, s in enumerate(steps):
                if n >= last or n in base or s["failed"] or dirty(s):
                    continue
                if s["name"] == "edit_file" and "refused" in s["fl"] and s["path"] in targets and any(e > n and steps[e]["path"] == s["path"] for e in edits):
                    refused.append(n)  # an edit the harness refuses, before the one that went through
                elif n + 1 in base and ((s["name"] == "run_command" and SEARCH.match(s["cmd"]) and err(s) and len(s["obs"]) < 600)
                                        or (s["name"] == "read_file" and "missing" in s["fl"])):
                    missed.append(n)  # a search that found nothing / a path that is not there, right before a kept step
            keep |= set(refused[-2:]) | set(missed[-2:])
            stats[tier + " refused edits kept"] += len(refused[-2:]); stats[tier + " misses kept"] += len(missed[-2:])
        keep = {n for n in keep if not steps[n]["failed"]}
        if not a.keep_foreign:
            if any(steps[n]["foreign"] and steps[n]["name"] in ("read_file", "edit_file") for n in keep):
                stats[tier + " drop: a kept view/edit is not in the harness format"] += 1; return None
            shown = ""
            for n in sorted(keep):
                s = steps[n]
                if s["name"] == "edit_file" and not err(s):
                    lines = [x.strip() for x in (s["args"].get("old_string") or "").split("\n") if len(x.strip()) >= 12]
                    if lines and not all(x in shown for x in lines):
                        stats[tier + " drop: an edit replaces text no kept step showed"] += 1; return None
                try:
                    d = json.loads(s["obs"])
                    # flow: an edit must replace text a read_file (or an earlier edit) showed, not lines seen in grep output
                    shown += "\n" + "\n".join(str(d.get(k) or "") for k in (("content", "diff") if mode == "flow" else ("content", "stdout", "diff")))
                    shown += "" if mode == "flow" else "\n" + str((d.get("details") or {}).get("stdout") or "")
                except (ValueError, AttributeError):
                    shown += "\n" + s["obs"]
                if s["name"] == "write_file":
                    shown += "\n" + (s["args"].get("content") or "")
                if s["name"] == "edit_file" and not err(s):
                    shown += "\n" + (s["args"].get("new_string") or "")
        keep = {n for n in keep if not steps[n]["failed"]}  # views/edits the source refused
        out = [m for k, m in enumerate(msgs) if k < idx[0]]
        for n in sorted(keep):
            s = steps[n]; am = copy.deepcopy(msgs[s["k"]])
            if s["name"] == "run_command":
                am["tool_calls"][0]["function"]["arguments"]["command"] = s["cmd"]
                stats[tier + " commands kept"] += 1
            tm = copy.deepcopy(msgs[s["k"] + 1])
            if mode == "flow" and s["name"] == "submit_patch" and s["obs"].startswith('{"status": "ok"'):
                # the teacher's patch also held its scratch and test files; the harness reports the diff of what was edited here
                done = [steps[m] for m in sorted(keep) if steps[m]["name"] in ("edit_file", "write_file") and not err(steps[m])]
                size = sum(len(json.loads(x["obs"]).get("diff") or "") if x["name"] == "edit_file" else len(x["args"].get("content") or "") for x in done)
                nfiles = len({x["path"] for x in done})
                s = dict(s, obs=json.dumps({"status": "ok", "patch_size": size + 90 * nfiles, "files_changed": nfiles}))
            tm["content"] = [{"type": "text", "text": s["obs"]}] if isinstance(tm["content"], list) else s["obs"]
            out += [am, tm]
        stats[tier + " steps kept"] += len(keep); stats[tier + " steps read"] += len(steps); stats[tier + " real edits kept"] += len(edits)
        if a.think_style == "plan" and th and len(th) == len(steps):
            return out, [plan_thought(steps[n], th[n], tier) for n in sorted(keep)]
        return out, ([th[n] for n in sorted(keep)] if th and len(th) == len(steps) else None)

    def think_row(rec, msgs, tools, tier, th):
        """Thinking ON: every assistant step carries a thought, the history keeps them, and the prompt of step k is the
        history up to its tool response plus the `<|channel>thought\\n` the server appends (the first step's prompt
        ends at `<|turn>model\\n` and the model opens the channel itself)."""
        idx = [k for k, m in enumerate(msgs) if m["role"] == "assistant"]
        if th is None or len(th) != len(idx) or any(len(msgs[k].get("tool_calls") or []) != 1 for k in idx):
            stats[tier + " drop: no thoughts for these steps"] += 1; return None
        for k, t in zip(idx, th):
            msgs[k]["reasoning_content"] = msgs[k]["reasoning"] = capped(t)
            stats[tier + " steps with teacher text"] += bool(t.strip()); stats[tier + " thought chars"] += len(msgs[k]["reasoning"])
        text = render(msgs, tools, False, True); ids = enc(text)
        if ids[0] != tok.bos_token_id or "<|think|>" not in text:
            stats[tier + " drop: thinking markers missing"] += 1; return None
        starts = [i for i in range(len(ids)) if ids[i] == CH and ids[i:i + len(MARK)] == MARK]
        if len(starts) != len(idx) or ids[-1] != T["<tool_response|>"]:
            stats[tier + " drop: thought markers do not match the steps"] += 1; return None
        spans = []
        for n, s0 in enumerate(starts[:len(idx)]):
            j = s0
            while j < len(ids) and ids[j] != T["<tool_call|>"]:
                j += 1
            nxt = starts[n + 1] if n + 1 < len(starts) else len(ids)
            if j + 1 >= len(ids) or ids[j + 1] != T["<|tool_response>"] or j > nxt:
                stats[tier + " drop: spans do not match the tool calls"] += 1; return None
            spans.append([s0, j + 2])
        pick = idx if not a.check_steps else sorted(set(idx[:2] + idx[-1:] + idx[len(idx) // 2:len(idx) // 2 + 1]))[:max(a.check_steps, 1)]
        for k in pick:
            p = enc(render(msgs[:k], tools, True, True)); s0 = spans[idx.index(k)][0]
            if k != idx[0]:
                p = p + MARK  # appended by the server after a tool response (native served prompts in the kit)
                s0 += len(MARK)
            if p != ids[:s0]:
                stats[tier + " drop: a step prompt is not a prefix of the history"] += 1; return None
        if a.finish:
            # The template renders no thought for a turn without a tool call, but the served prompt after the last tool
            # response still ends with the thought marker, so the closing turn is written out by hand:
            # marker, a filler thought, <channel|>, the closing text, <turn|>.
            tail = enc("<|channel>thought\n" + a.thought_filler + "\n") + [tok.convert_tokens_to_ids("<channel|>")] + enc(a.finish) + [T["<turn|>"]]
            assert tail[:len(MARK)] == MARK, tail[:6]
            spans.append([len(ids), len(ids) + len(tail)]); ids = ids + tail
        issue = rec.get("issue_id") or rec.get("instance") or rec.get("task_id")
        stats[tier + " kept"] += 1; stats[tier + " tokens"] += len(ids); stats[tier + " target tokens"] += sum(e - s for s, e in spans)
        return {"id": rec["id"], "issue": issue, "repo": (rec.get("repo") or rec.get("repository") or "").lower(),
                "tier": tier, "ids": ids, "spans": spans}

    with a.out.open("w") as out:
        sources = [(t, a.kit / name) for t in a.tiers.split(",") if t for name in FILES[t]] + [("source", f) for f in a.records]
        counts = collections.Counter()
        for tier, path in sources:
            if True:
                for line in open(path, encoding="utf-8"):
                    if a.limit and counts[tier] >= a.limit:
                        break
                    rec = json.loads(line); counts[tier] += 1; stats[tier + " read"] += 1
                    msgs = served_history(rec["messages"]); tools = rec["tools"]
                    if tier == "source":  # self-contained: thoughts, patch files and step flags travel in the record
                        thoughts[rec["id"]] = rec["thoughts"]; patch_files[rec["id"]] = rec["patch_files"]
                        flagged[rec["id"]] = {int(k): set(v) for k, v in rec["flags"].items()}
                    elif render(msgs, tools, False, True) != rec["rendered_history"]:
                        stats[tier + " drop: thinking-on render differs from the kit"] += 1; continue
                    if a.system_file and msgs[0]["role"] == "system":
                        msgs[0]["content"][0]["text"] = a.system_file.read_text().rstrip("\n")
                    if a.system_suffix and msgs[0]["role"] == "system":
                        msgs[0]["content"][0]["text"] += a.system_suffix
                    if tail:
                        u = msgs[1]["content"][0]["text"]; cut = u.find("\n\n## Task Budget")
                        if tree_text is not None:
                            t = tree_text.get(f"{rec['repo']}@{rec['base_commit']}")
                        else:
                            tf = a.trees / f"{rec['repo'].replace('/', '__')}__{rec['base_commit']}.json"
                            listing = json.loads(tf.read_text()) if tf.exists() else {}
                            t = harness_tree(listing["entries"], tail["pruned_top_dirs"]) if "entries" in listing else None
                        if msgs[1]["role"] != "user" or cut < 0 or t is None:
                            stats[tier + " drop: no task prompt boundary or no file listing"] += 1; continue
                        msgs[1]["content"][0]["text"] = u[:cut] + "\n\n" + tail[a.graph].replace("@@TREE@@", t)
                        stats[tier + " tree lines"] += t.count("\n") + 1
                    if a.drop_tools:
                        drop = set(a.drop_tools.split(",")); used = {c["function"]["name"] for m in msgs for c in m.get("tool_calls") or []}
                        if used & drop:
                            stats[tier + " drop: uses a dropped tool"] += 1; continue
                        tools = [t for t in tools if t["function"]["name"] not in drop]
                        assert len(tools) == len(rec["tools"]) - len(drop), [t["function"]["name"] for t in rec["tools"]]
                    th = thoughts.get(rec["id"])
                    if a.prune:
                        got = prune_steps(rec, msgs, th, tier)
                        if got is None:
                            continue
                        if a.fit:
                            n_tok = len(enc(render(got[0], tools, False, False)))
                            if n_tok > a.fit and a.prune != "min":
                                again = prune_steps(rec, msgs, th, tier, mode="min")
                                if again is not None:
                                    got = again; stats[tier + " trimmed to the minimum to fit"] += 1
                                    n_tok = len(enc(render(got[0], tools, False, False)))
                            if n_tok > a.fit:
                                stats[tier + " drop: over --fit even at the minimum"] += 1; continue
                        msgs, th = got
                    if a.think:
                        row = think_row(rec, msgs, tools, tier, th)
                        if row:
                            out.write(json.dumps(row) + "\n")
                        continue
                    full_msgs = msgs + ([{"role": "assistant", "content": [{"type": "text", "text": a.finish}]}] if a.finish else [])
                    text = render(full_msgs, tools, False, False); ids = enc(text)
                    if ids[0] != tok.bos_token_id or "<|think|>" in text or "<|channel>" in text:
                        stats[tier + " drop: unexpected thinking markers"] += 1; continue
                    # model spans: <|tool_call> ... <tool_call|> <|tool_response>
                    spans = []; i = 0; ok = True
                    while i < len(ids):
                        if ids[i] == T["<|tool_call>"]:
                            j = i
                            while j < len(ids) and ids[j] != T["<tool_call|>"]:
                                j += 1
                            if j + 1 >= len(ids) or ids[j + 1] != T["<|tool_response>"]:
                                ok = False; break
                            spans.append([i, j + 2]); i = j + 2
                        else:
                            i += 1
                    calls = [m for m in msgs if m["role"] == "assistant" and m.get("tool_calls")]
                    if not ok or len(spans) != sum(len(m["tool_calls"]) for m in calls) or any(len(m["tool_calls"]) != 1 for m in calls):
                        stats[tier + " drop: spans do not match the tool calls"] += 1; continue
                    # every step's generation prompt must be a token-exact prefix ending right before its span
                    idx = [k for k, m in enumerate(msgs) if m["role"] == "assistant"]
                    pick = idx if not a.check_steps else sorted(set(idx[:2] + idx[-1:] + idx[len(idx) // 2:len(idx) // 2 + 1]))[:max(a.check_steps, 1)]
                    good = True
                    for k in pick:
                        p = enc(render(msgs[:k], tools, True, False)); s = spans[idx.index(k)][0]
                        if len(p) != s or p != ids[:s]:
                            good = False; break
                    if not good:
                        stats[tier + " drop: a step prompt is not a prefix of the history"] += 1; continue
                    if a.finish:
                        # closing text: everything after the last tool response through <turn|>
                        last = max(e for _, e in spans)
                        r = next((x for x in range(len(ids) - 1, last - 1, -1) if ids[x] == T["<tool_response|>"]), None)
                        t_end = next((x for x in range(len(ids) - 1, 0, -1) if ids[x] == T["<turn|>"]), None)
                        if r is None or t_end is None or t_end <= r:
                            stats[tier + " drop: closing text not found"] += 1; continue
                        spans.append([r + 1, t_end + 1])
                    if a.loss == "edit-phase":
                        names = [m["tool_calls"][0]["function"]["name"] for m in calls]
                        first = next((n for n, x in enumerate(names) if x in ("edit_file", "write_file")), None)
                        if first is None:
                            stats[tier + " drop: no edit to train on"] += 1; continue
                        stats[tier + " context-only calls"] += first; spans = spans[first:]
                    issue = rec.get("issue_id") or rec.get("instance") or rec.get("task_id")
                    out.write(json.dumps({"id": rec["id"], "issue": issue, "repo": (rec.get("repo") or rec.get("repository") or "").lower(),
                                          "tier": tier, "ids": ids, "spans": spans}) + "\n")
                    stats[tier + " kept"] += 1; stats[tier + " tokens"] += len(ids); stats[tier + " target tokens"] += sum(e - s for s, e in spans)
    for k, v in sorted(stats.items()):
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
