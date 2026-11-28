"""Build and push the Kaggle gate notebook.

A/B mode (L4x4, the scorer's vLLM): run bundles on the same tasks.
    .venv/bin/python tools/kaggle_gate.py submissions/e4b_base submissions/e4b_think4k --run r002        # dry run
    .venv/bin/python tools/kaggle_gate.py submissions/e4b_base submissions/e4b_think4k --run r002 --yes  # push

Gold mode (CPU only, no GPU quota): grade every task's gold patch and an empty patch in the gate's sandbox.
Run it after any change to the sandbox; every gold patch should resolve and no empty patch should.
    .venv/bin/python tools/kaggle_gate.py --gold --run g001 --yes

Defaults: all 68 tasks of kodikas/g4-mined-benchmark; A/B at concurrency 12 and time scale 2.0 (a 5-minute
bundle cap becomes 10 minutes of wall clock, to offset the per-stream slowdown from running 12 at once).
Tasks run in kaggle/scorer_sandbox.py's DockerSandbox (CPython 3.13, the scorer image's packages, the harness's
Docker-path wheel injection). The notebook runs offline: CPython 3.13 and the extra wheels come from the output of
the CPU notebook rishadsy/g4-scorer-env (tools/build_scorer_env.py), because GPU sessions here can't enable internet.
Afterwards, fetch results with:
    .venv/bin/kaggle kernels output rishadsy/g4-gate -p runs/kaggle/<run>     (or rishadsy/g4-gold)
L4x4 sessions use GPU quota at twice the normal rate, and the L4 queue can take hours to start a session.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import io
import json
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KAGGLE = str(ROOT / ".venv" / "bin" / "kaggle")
USER = "rishadsy"
# The Python 3.12 image the host's starter notebook pins; the harness wheelhouse is cp312-only.
DOCKER_IMAGE = "gcr.io/kaggle-private-byod/python@sha256:37c64f7dd9c54116ecd1bcc88817c5469b88387388fade02bfa8bf3fc647d461"
MAX_SOURCE = 1_000_000  # Kaggle's kernel source size cap
ENV_KERNEL = f"{USER}/g4-scorer-env"  # its output: offline CPython 3.13 and wheels (tools/build_scorer_env.py)


def candidates_tgz(paths: list[Path], skip_weights: dict | None = None) -> bytes:
    """The bundles as one archive. With `skip_weights` (a dict to fill), adapter weights are left out and recorded
    as {path in the archive: sha256}: they are too big for the kernel source, and the runner copies them in from an
    attached notebook output (--adapter-kernel) by that hash."""
    import hashlib
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for p in paths:
            for f in sorted(p.rglob("*")):
                if f.is_file() and f.name != ".DS_Store":
                    if skip_weights is not None and f.suffix == ".safetensors":
                        skip_weights[f"{p.name}/{f.relative_to(p)}"] = hashlib.sha256(f.read_bytes()).hexdigest()
                        continue
                    tf.add(f, arcname=f"{p.name}/{f.relative_to(p)}")
    return buf.getvalue()


def module_body(path: Path) -> str:
    """A module's source without its `if __name__ == "__main__":` block, for inlining into the kernel."""
    src = path.read_text()
    return src.split('\nif __name__ == "__main__":')[0]


def grade_items(run_dir: Path, tasks_jsonl: Path, keep: set[str]) -> list[dict]:
    """Attempt patches archived by DockerSandbox (RUN_DIR/attempts/<candidate>/<sandbox>/attempt<k>.patch plus
    revs.txt, the checkout's commits), matched to tasks by base commit."""
    by_commit = {}
    for line in open(tasks_jsonl):
        t = json.loads(line)
        by_commit[t["base_commit"]] = t["instance_id"]
    # snapshot histories were re-imported, so base_commit often isn't in them; snapshot_heads.json (each
    # snapshot tarball's own HEAD, see tools/snapshot_heads.py) is
    heads = tasks_jsonl.parent / "snapshot_heads.json"
    if heads.is_file():
        by_commit.update({sha: iid for iid, sha in json.loads(heads.read_text()).items() if sha})
    items = []
    for d in sorted((run_dir / "attempts").glob("*/*")):
        revs = (d / "revs.txt").read_text().split() if (d / "revs.txt").is_file() else []
        iid = next((by_commit[r] for r in revs if r in by_commit), None)
        if iid is None or iid not in keep:
            continue
        for p in sorted(d.glob("attempt*.patch")):
            body = p.read_text(errors="replace")
            if body.strip():
                items.append({"instance_id": iid, "label": f"{d.parent.name}/{p.stem}", "patch": body})
    if not items:
        raise SystemExit(f"no archived attempt patches under {run_dir}/attempts")
    return items


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("candidates", nargs="*")
    ap.add_argument("--run", required=True, help="run label, e.g. r002 or g001")
    ap.add_argument("--gold", action="store_true", help="CPU gold-patch check instead of an A/B")
    ap.add_argument("--recall-kinds", default=None, help="with --recall: S (adapter screen: plain prompt on the base twice and on every candidate's adapter), T (adapter screen in the served format: the first edit of held-out reference trajectories, needs edit_probe.json on the machine), E1 (worked examples, same file first) and/or "
                    "E2 (worked examples by statement similarity) instead of the P0/P1/P2 prompts")
    ap.add_argument("--recall", type=float, default=None, metavar="MINUTES",
                    help="GPU, no agent: ask the candidate's model, per task, for the fix with and without a "
                         "'recall upstream' instruction, for this many minutes (kaggle/gate_runner.py recall_probe)")
    ap.add_argument("--grade", default=None, metavar="RUN_DIR",
                    help="CPU grading of a finished A/B's archived best-of-N attempt patches (RUN_DIR/attempts)")
    ap.add_argument("--repair", default=None, metavar="SCRIPT",
                    help="CPU check of an environment-repair script: gold + repair should resolve, empty + repair not")
    ap.add_argument("--data", default="kodikas/g4-mined-benchmark",
                    help="a Kaggle dataset with tasks.jsonl and snapshots/, or 'competition' for the 129 public tasks")
    ap.add_argument("--local-tasks", default="data/g4-mined-kodikas/tasks.jsonl", help="local copy, for the task ids")
    ap.add_argument("--split", default="all", help="all, or train/dev/test from the dataset's splits.json")
    ap.add_argument("--repo", default=None, help="only tasks whose id contains this, e.g. fastapi")
    ap.add_argument("--valid-from", default=None,
                    help="a gold run's gold/gold_check.jsonl: keep only tasks the scorer's environment can grade "
                         "(gold patch resolves, empty patch doesn't)")
    ap.add_argument("--tasks-from", default=None, metavar="RUN_JSON",
                    help="use exactly the task ids of an earlier run (runs/kaggle/r013.json), to repeat it")
    ap.add_argument("--concurrency", type=int, default=None, help="default 12 for A/B, 4 for gold")
    ap.add_argument("--time-scale", type=float, default=2.0)
    ap.add_argument("--yes", action="store_true", help="actually push (starts a Kaggle session)")
    ap.add_argument("--backend", choices=("mimic", "stock", "fresh"), default="mimic",
                    help="stock: the harness's own SubprocessManager, as in the host's starter notebook (what the "
                         "board behaves like); mimic: the Docker-path replay in kaggle/scorer_sandbox.py")
    ap.add_argument("--adapter-kernel", default=None, metavar="USER/SLUG",
                    help="a notebook whose output holds the candidates' adapter weights (rishadsy/g4-lora): the weights "
                         "are left out of the kernel source and copied in on Kaggle, matched by sha256")
    ap.add_argument("--slug", default=None, help="notebook name instead of g4-gate / g4-gold: a second run next to one "
                                                 "that is still going (a push to the same notebook would replace it)")
    ap.add_argument("--adapter-dataset", default=None, metavar="USER/SLUG",
                    help="a private dataset that holds the candidates' adapter weights (for adapters trained off "
                         "Kaggle); attached as an input, the weights are matched by sha256 like --adapter-kernel")
    ap.add_argument("--pod", action="store_true",
                    help="write the same script to dist/pod/<run>.py for the rented GPU (tools/pod_gate.sh) "
                         "and stop: nothing is pushed to Kaggle and dist/g4-gate is left alone")
    args = ap.parse_args()

    cands = [Path(c).resolve() for c in args.candidates]
    cpu = args.gold or bool(args.grade) or bool(args.repair)
    if cpu == bool(cands):
        raise SystemExit("give candidate bundles for an A/B, or --gold / --grade / --repair with none")
    names = [c.name for c in cands]
    if len(set(names)) != len(names):
        raise SystemExit("candidate folder names must differ")
    for c in cands:  # same checks as the scorer, before spending GPU time
        out = subprocess.run([str(ROOT / ".venv/bin/python"), str(ROOT / "tools/validate_bundle.py"), str(c)],
                             capture_output=True, text=True)
        print(out.stdout.strip())
        if out.returncode:
            raise SystemExit(1)
    model = None
    if cands:
        models = set()
        for c in cands:  # the root agent.yaml and any sub-agent files (a SequentialAgent root declares no model)
            for y in [c / "agent.yaml", *sorted(c.glob("sub_agents/*.yaml"))]:
                for line in y.read_text().splitlines():
                    if line.strip().startswith("model:"):
                        models.add(line.split(":", 1)[1].strip().strip("'\"").split("/")[-1])
        if len(models) != 1:
            raise SystemExit(f"all candidates must declare the same model, got {models}")
        model = models.pop()

    if args.data == "competition":
        args.local_tasks = "data/competition/tasks.jsonl"
    tasks = [json.loads(line)["instance_id"] for line in open(ROOT / args.local_tasks)]
    if args.split != "all":
        splits = json.load(open(Path(ROOT / args.local_tasks).parent / "splits.json"))
        keep = set(splits[args.split])
        tasks = [t for t in tasks if t in keep]
    if args.repo:
        tasks = [t for t in tasks if args.repo in t]
    if args.valid_from:
        rows = [json.loads(line) for line in open(args.valid_from) if line.strip()]
        gold = {r["instance_id"] for r in rows if r["kind"] == "gold" and r["resolved"]}
        empty_fail = {r["instance_id"] for r in rows if r["kind"] == "empty" and not r["resolved"]}
        dropped = [t for t in tasks if t not in gold & empty_fail]
        tasks = [t for t in tasks if t in gold & empty_fail]
        print(f"--valid-from: kept {len(tasks)}, dropped {len(dropped)} the scorer's environment can't grade")
    if args.tasks_from:
        want = json.load(open(args.tasks_from))["task_ids"]
        missing = [t for t in want if t not in tasks]
        if missing:
            raise SystemExit(f"--tasks-from: {len(missing)} ids are not in {args.local_tasks}")
        tasks = want
        print(f"--tasks-from: {len(tasks)} tasks, as in {args.tasks_from}")
    if not tasks:
        raise SystemExit("no tasks selected")

    items = grade_items(Path(args.grade), ROOT / args.local_tasks, set(tasks)) if args.grade else None
    if args.grade:
        tasks = sorted({it["instance_id"] for it in items})
        print(f"--grade: {len(items)} attempt patches over {len(tasks)} tasks")
    mode = "grade" if args.grade else "repair" if args.repair else "gold" if args.gold else "recall" if args.recall else "ab"
    conc = args.concurrency or (4 if cpu else 12)
    run = {"run": args.run, "mode": mode, "model": model, "data_slug": "competitions/gemma-4-developer-agent" if args.data == "competition" else args.data.split("/")[-1], "task_ids": tasks,
           "concurrency": conc, "time_scale": args.time_scale, "candidates": names, "backend": args.backend}
    if args.recall:
        run["recall_minutes"] = args.recall
        if args.recall_kinds:
            run["recall_kinds"] = args.recall_kinds.split(",")
    cand_payload = None
    if cands:
        weights = {} if ((args.adapter_kernel or args.adapter_dataset) and not args.pod) else None
        cand_payload = candidates_tgz(cands, weights)
        if weights:
            run["adapter_weights"] = weights
            print("adapter weights left out of the source:", {k: v[:12] for k, v in weights.items()})
    src = (ROOT / "kaggle" / "gate_runner.py").read_text()
    src = src.replace("# @@SCORER_SANDBOX@@", module_body(ROOT / "kaggle" / "scorer_sandbox.py"))
    src = src.replace("# @@GOLD_CHECK@@", module_body(ROOT / "kaggle" / "gold_check.py"))
    src = src.replace("__RUN_JSON_B64__", base64.b64encode(json.dumps(run).encode()).decode())
    if items is not None:
        payload = gzip.compress(json.dumps(items).encode())
    elif args.repair:
        payload = gzip.compress(Path(args.repair).read_bytes())
    else:
        payload = cand_payload
    src = src.replace("__CANDIDATES_TGZ_B64__", base64.b64encode(payload).decode())
    if len(src.encode()) > MAX_SOURCE:
        raise SystemExit(f"kernel source is {len(src.encode())} bytes, over Kaggle's 1 MB cap")
    compile(src, "gate.py", "exec")

    if args.pod:
        pod = ROOT / "dist" / "pod"
        pod.mkdir(parents=True, exist_ok=True)
        (pod / f"{args.run}.py").write_text(src)
        (ROOT / "runs" / "pod").mkdir(parents=True, exist_ok=True)
        (ROOT / "runs" / "pod" / f"{args.run}.json").write_text(json.dumps(run, indent=2))
        print(f"pod run {args.run} ({mode}): {names or mode} on {len(tasks)} tasks, concurrency {conc}, "
              f"time scale {args.time_scale} -> dist/pod/{args.run}.py")
        return

    slug = args.slug or ("g4-gold" if cpu else "g4-gate")
    kdir = ROOT / "dist" / slug
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "gate.py").write_text(src)
    meta = {
        "id": f"{USER}/{slug}", "title": slug, "code_file": "gate.py", "language": "python",
        "kernel_type": "script", "is_private": True, "enable_gpu": not cpu, "enable_tpu": False,
        # GPU sessions in this competition can't enable internet ("Internet cannot be enabled for this competition
        # with the current accelerator"), so both modes run offline from the g4-scorer-env notebook's output
        "enable_internet": False, "docker_image": DOCKER_IMAGE,
        "dataset_sources": ["metric/gemma-4-developer-agent-wheelhouse"] + ([] if args.data == "competition" else [args.data])
                           + ([d for d in args.adapter_dataset.split(",") if d] if args.adapter_dataset else []),
        "competition_sources": ["gemma-4-developer-agent"],
        "model_sources": [f"google/gemma-4/Other/{model}/2"] if model else [],
        "kernel_sources": [ENV_KERNEL] + ([k for k in args.adapter_kernel.split(",") if k] if args.adapter_kernel else []),
    }
    if not cpu:
        meta["machine_shape"] = "NvidiaL4"
    (kdir / "kernel-metadata.json").write_text(json.dumps(meta, indent=2))
    print(f"run {args.run} ({mode}): {names or ('repair script' if args.repair else 'gold patches')} on {len(tasks)} tasks of {args.data}"
          f"{', model ' + model if model else ''}, concurrency {conc}; source {len(src.encode())} bytes -> dist/{slug}")
    if not args.yes:
        print(f"dry run: kernel written to dist/{slug}; rerun with --yes to push")
        return
    out = subprocess.run([KAGGLE, "kernels", "push", "-p", str(kdir)], capture_output=True, text=True)
    print((out.stdout + out.stderr).strip())
    (ROOT / "runs" / "kaggle").mkdir(parents=True, exist_ok=True)
    (ROOT / "runs" / "kaggle" / f"{args.run}.json").write_text(json.dumps(run, indent=2))


if __name__ == "__main__":
    main()
