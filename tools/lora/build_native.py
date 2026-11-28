"""Training rows from my own solved sessions (the traces of gate runs): the exact served format, the model's own
thoughts, natural flow, sessions that fit under the scorer's compaction line because they had to.

    .tvenv/bin/python -I tools/lora/build_native.py --tok data/models/gemma-4-e4b-it-qat-w4a16-ct --kit data/kit \
        --out data/lora/native_comp.jsonl --family comp

A session is kept only if it can be re-rendered exactly: at every step the prompt built from the trace (system prompt
+ the framework's suffix, task prompt, earlier thoughts / calls / tool responses, the bundle's tools) has the server's
`prompt_tokens` (E4B sessions: equal; 31B sessions were served with a slightly different template: a constant
difference over the session is accepted). Sessions whose context the scorer rewrote (prompt tokens drop) are left out.

Row: {"id", "issue", "repo", "tier": "native_e4b" | "native_31b", "ids", "spans"} like build_whole.py; a span is one
assistant turn: thought, call(s), and the `<|tool_response>` token that ends the turn. The closing text turn is not
trained (the session is over once the patch is submitted).
"""
from __future__ import annotations

import argparse, collections, glob, json, os, re
from pathlib import Path

def suffix(name, description=""):
    """What the framework appends to the bundle's instruction: the agent's own name (and description, if it has one)."""
    return f'\n\n\nYou are an agent. Your internal name is "{name}".' + (f' The description about you is "{description}".' if description else "")
COMP = re.compile(r"^(mined_)?(fastapi|rich|requests|httpx)_")


def bundle_of(results_dir: Path, root: Path):
    """(tool names in order, thinking on?) of the bundle a results dir was produced with."""
    arm = results_dir.name
    for cand in (results_dir.parent.parent / "candidates" / arm, root / "submissions" / arm):
        y = cand / "agent.yaml"
        if y.is_file():
            text = y.read_text()
            m = re.search(r"(?m)^tools:\n((?:[ \t]+-[ \t]*\S+\n?)+)", text)
            names = re.findall(r"-[ \t]*(\S+)", m.group(1)) if m else []
            s = cand / "configs" / "sampling.yaml"
            b = re.search(r"thinking_budget:\s*(\d+)", s.read_text()) if s.is_file() else None
            nm = re.search(r"(?m)^name:\s*(\S+)", text); ds = re.search(r'(?m)^description:\s*"?(.*?)"?\s*$', text)
            return names, (int(b.group(1)) > 0 if b else True), str(cand), bool(re.search(r"(?m)^skills:", text)), \
                (nm.group(1) if nm else "swe_agent", ds.group(1) if ds else "")
    return None, None, None, None, None


def main() -> None:
    A = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    A.add_argument("--tok", type=Path, required=True); A.add_argument("--kit", type=Path, required=True, help="for the tool declarations")
    A.add_argument("--out", type=Path, required=True)
    A.add_argument("--runs", default="runs/**/task_results.jsonl", help="glob of task_results.jsonl files")
    A.add_argument("--family", choices=["comp", "fresh", "both"], default="comp", help="comp: tasks from the competition's "
                   "repositories (fastapi, rich, requests, httpx); fresh: the 33 held-out repositories")
    A.add_argument("--models", default="e4b,31b"); A.add_argument("--max-tokens", type=int, default=14336)
    A.add_argument("--per-task", type=int, default=0, help="at most this many sessions per (model, task), shortest first (0 = all)")
    A.add_argument("--thinking", choices=["on", "off", "both"], default="on", help="keep sessions served with thinking on / off")
    A.add_argument("--serve-name", default="swe_agent", help="agent name of the bundle the adapter will be served with: rows "
                   "are checked against the server with the session's own name, then written with this one")
    A.add_argument("--exclude-arms", default="", help="comma list of arm names (results dir names) to leave out")
    a = A.parse_args()
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(a.tok, local_files_only=True)
    decl = {t["function"]["name"]: t for t in json.loads(open(a.kit / "lora_external_A.jsonl").readline())["tools"]}
    T = {t: tok.convert_tokens_to_ids(t) for t in ("<|tool_call>", "<tool_call|>", "<|tool_response>", "<tool_response|>")}
    root = Path(__file__).resolve().parents[2]
    SKILL = json.loads((root / "data" / "lora" / "skill_header.json").read_text())
    want = set(a.models.split(",")); skip_arms = set(x for x in a.exclude_arms.split(",") if x)
    stats = collections.Counter(); rows = []

    def render(msgs, tools, gen, think):
        return tok.apply_chat_template(msgs, tools=tools, add_generation_prompt=gen, tokenize=True, enable_thinking=think, return_dict=True)["input_ids"]

    for tr in sorted(glob.glob(a.runs, recursive=True)):
        d = Path(tr).parent
        if not (d / "traces").is_dir() or d.name in skip_arms:
            continue
        names, think, where, skills, ident = bundle_of(d, root)
        if names is None:
            stats["results dirs without a bundle"] += 1; continue
        if any(n not in decl for n in names):
            stats["results dirs whose bundle has an unknown tool"] += 1; continue
        if a.thinking != "both" and think != (a.thinking == "on"):
            stats["results dirs skipped: thinking " + ("on" if think else "off")] += 1; continue
        tools = [decl[n] for n in names]
        sys_tail = suffix(*ident); serve_tail = suffix(a.serve_name)
        if skills:  # the framework's skill tools and its instruction block (data/lora/skill_header.json, made with its own code)
            tools = tools + SKILL["tools"]; sys_tail += "\n\n" + SKILL["instruction"]; serve_tail += "\n\n" + SKILL["instruction"]
        known = {t["function"]["name"] for t in tools}
        for line in open(tr):
            r = json.loads(line); tid = r.get("task_id") or r.get("instance_id")
            if not r.get("resolved"):
                continue
            fam = "comp" if COMP.match(tid) else "fresh"
            if a.family != "both" and fam != a.family:
                continue
            f = d / "traces" / f"trace_{tid}.json"
            if not f.is_file():
                continue
            t = json.load(open(f))
            model = next((s.get("model_name") for s in t["steps"] if s.get("model_name")), "") or ""
            m = "31b" if "31b" in model else "e4b" if "e4b" in model else "?"
            if m not in want:
                continue
            stats[f"{m} solved sessions"] += 1
            msgs = []; turns = []; ok = True; why = ""
            # one model response is listed as up to three steps with the same timestamp: its thought
            # (event_type "thinking"), its text ("text") and its tool call(s)
            groups = []
            for s in t["steps"]:
                src = s.get("source"); ts = (s.get("extra") or {}).get("timestamp")
                if src == "agent" and groups and groups[-1][0] == "agent" and ts is not None and \
                        (groups[-1][1][0].get("extra") or {}).get("timestamp") == ts:
                    groups[-1][1].append(s)
                else:
                    groups.append((src, [s]))
            for src, ss in groups:
                s = ss[0]
                if src == "system":
                    msgs.append({"role": "system", "content": [{"type": "text", "text": s["message"] + sys_tail}]})
                elif src == "user":
                    if len(msgs) != 1:
                        ok, why = False, "more than one user message"; break
                    msgs.append({"role": "user", "content": [{"type": "text", "text": s["message"]}]})
                elif src == "agent":
                    calls = []; res = []
                    for x in ss:
                        cs = x.get("tool_calls") or []; o = x.get("observation") or {}
                        rs = o.get("results") or ([o] if "content" in o else [])
                        if len(rs) != len(cs):
                            ok, why = False, "calls without results"; break
                        calls += cs; res += rs
                    if not ok:
                        break
                    if not calls:
                        continue  # text turn: the last one closes the session; one in the middle shows up in the token check
                    u = next((x["metrics"] for x in ss if "prompt_tokens" in (x.get("metrics") or {})), None) or \
                        next(((c.get("extra") or {}).get("usage") for c in calls if ((c.get("extra") or {}).get("usage") or {}).get("prompt_tokens")), None) or {}
                    if not u.get("prompt_tokens"):
                        ok, why = False, "no usage for a step"; break
                    turns.append((len(msgs), u["prompt_tokens"]))
                    kind = lambda x: (x.get("extra") or {}).get("event_type")
                    thought = "".join(x.get("message") or "" for x in ss if kind(x) == "thinking")
                    said = "".join(x.get("message") or "" for x in ss if kind(x) == "text")
                    if any((x.get("message") or "").strip() and kind(x) not in ("thinking", "text") for x in ss):
                        ok, why = False, "a message that is neither thought nor text"; break
                    am = {"role": "assistant", "content": [{"type": "text", "text": said}] if said else "", "tool_calls": [
                        {"id": c["tool_call_id"], "type": "function", "function": {"name": c["function_name"], "arguments": c["arguments"]}} for c in calls]}
                    stats[f"{m} turns with text next to the call"] += bool(said)
                    if think and thought.strip():
                        am["reasoning_content"] = am["reasoning"] = thought
                    msgs.append(am)
                    for c, x in zip(calls, res):
                        if not isinstance(x.get("content"), str):
                            ok, why = False, "tool result is not text"; break
                        raw = x["content"]
                        if "\\u" in raw:  # the trace escapes non-ASCII characters; the model was shown them as they are
                            try:
                                raw = json.dumps(json.loads(raw), ensure_ascii=False)
                            except ValueError:
                                pass
                        msgs.append({"role": "tool", "tool_call_id": c["tool_call_id"], "name": c["function_name"], "content": raw})
                    if not ok:
                        break
            if not ok or len(msgs) < 4 or not turns:
                stats[f"{m} drop: {why or 'no steps'}"] += 1; continue
            pts = [p for _, p in turns]
            if any(b < x - 500 for x, b in zip(pts, pts[1:])):
                stats[f"{m} drop: context was rewritten (compaction)"] += 1; continue
            if any(c["function"]["name"] not in known for mm in msgs for c in mm.get("tool_calls") or []):
                stats[f"{m} drop: called an undeclared tool"] += 1; continue
            try:
                full = render(msgs, tools, False, think)
            except Exception as e:  # e.g. arguments that are not a mapping
                stats[f"{m} drop: template error"] += 1; continue
            if len(full) > a.max_tokens:
                stats[f"{m} drop: over --max-tokens"] += 1; continue
            spans = []; diffs = []
            for k, served in turns:
                p = render(msgs[:k], tools, True, think)
                diffs.append(len(p) - served)
                if full[:len(p)] != p:
                    ok, why = False, "a step prompt is not a prefix of the history"; break
                j = len(p)
                while j < len(full) and full[j] != T["<|tool_response>"]:
                    j += 1
                if j >= len(full) or T["<|tool_call>"] not in full[len(p):j]:
                    ok, why = False, "no tool call where the turn should be"; break
                spans.append([len(p), j + 1])
            if not ok:
                stats[f"{m} drop: {why}"] += 1; continue
            exact = all(x == 0 for x in diffs)
            # the same small difference at every step = the fixed header differed by a few tokens in that run (an earlier
            # harness version); the turns themselves are rendered as the server rendered them
            const = len(set(diffs)) == 1 and abs(diffs[0]) <= 10
            if not (exact or const) and os.environ.get("NATIVE_DEBUG") and stats["debug shown"] < 12:
                stats["debug shown"] += 1; print("DIFF", str(d)[-40:], tid, "bundle", where[-28:], diffs[:14], flush=True)
            if not (exact or const):
                stats[f"{m} drop: prompt tokens differ from the server's (varying difference)"] += 1; continue
            stats[f"{m} kept ({'exact' if exact else 'constant offset ' + str(sorted(set(diffs)))})"] += 1
            stats[f"{m} kept: {'skill' if skills else 'plain'} bundle, {fam}"] += 1
            if serve_tail != sys_tail:
                # the row gets the name the serving bundle will have; only the system turn changes, so every span moves by
                # the same number of tokens
                base_text = msgs[0]["content"][0]["text"][:-len(sys_tail)]
                msgs[0]["content"][0]["text"] = base_text + serve_tail
                full2 = render(msgs, tools, False, think); delta = len(full2) - len(full); cut = spans[0][0]
                if full2[cut + delta:] != full[cut:]:
                    stats[f"{m} drop: could not rename the agent in the header"] += 1; continue
                full = full2; spans = [[x + delta, y + delta] for x, y in spans]; stats["rows with the agent renamed"] += 1
            tid = re.sub(r"^mined_", "", tid)
            rows.append({"id": f"{d.parent.parent.name}/{d.name}/{tid}", "issue": tid, "repo": tid.rsplit("_", 1)[0], "tier": "native_" + m, "family": fam,
                         "ids": full, "spans": spans, "_n": len(full)})
    if a.per_task:
        by = collections.defaultdict(list)
        for r in rows:
            by[(r["tier"], r["issue"])].append(r)
        rows = [r for k in sorted(by) for r in sorted(by[k], key=lambda x: x["_n"])[:a.per_task]]
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w") as out:
        for r in rows:
            n = r.pop("_n"); out.write(json.dumps(r) + "\n")
            stats[r["tier"] + " rows"] += 1; stats[r["tier"] + " tokens"] += n; stats[r["tier"] + " target tokens"] += sum(e - s for s, e in r["spans"])
            stats[r["tier"] + " turns"] += len(r["spans"])
    for t in ("native_e4b", "native_31b"):
        stats[t + " unique tasks"] = len({r["issue"] for r in rows if r["tier"] == t})
    for k, v in sorted(stats.items()):
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
