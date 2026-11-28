# Grades known answers through the harness's own verify_task in a DockerSandbox: each task's gold patch must
# resolve and an empty patch must not. If both hold for every task, the sandbox grades like the scorer.
# The dataset's verdicts.jsonl records the same check on the authors' Docker sandbox.
#
#     .venv/bin/python kaggle/gold_check.py --tasks T.jsonl --snapshots S --wheels W --docker-dir D --ids a b c   (local)
# On Kaggle, tools/kaggle_gold.py inlines this file into a CPU notebook.

import asyncio
import json
import time
from pathlib import Path


async def gold_check(sb, tasks_path: Path, snapshots_dir: Path, ids, concurrency: int, out: Path, kinds=("gold", "empty")):
    from swegemma.config import EvalConfig
    from swegemma.deduplication import resolve_task_snapshot_paths
    from swegemma.harness.verification import verify_task
    from swegemma.models.task import load_tasks

    tasks = [t for t in load_tasks(tasks_path) if not ids or t.instance_id in set(ids)]
    out.mkdir(parents=True, exist_ok=True)
    cfg = EvalConfig(tasks_path=tasks_path, snapshots_dir=snapshots_dir, results_dir=out, submission_dir=out,
                     models={}, sandbox="subprocess", wheels_dir=sb.task_wheels)
    sem = asyncio.Semaphore(concurrency)
    rows = []

    async def one(task, kind):
        snap, base, pp = resolve_task_snapshot_paths(snapshots_dir, task.instance_id, task.repo)
        async with sem:
            t0 = time.perf_counter()
            try:
                r = await verify_task(sb, cfg, task, snap, base_snapshot_path=base, patch_path=pp,
                                      agent_patch=task.patch if kind == "gold" else "", start_time=t0)
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": bool(r.resolved),
                       "exit": r.test_exit_code, "error": r.error, "seconds": round(time.perf_counter() - t0, 1),
                       "head": (r.test_output or "")[:1200], "tail": (r.test_output or "")[-2500:]}
            except Exception as e:  # a harness crash is a finding, not a reason to stop
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": False, "exit": None,
                       "error": f"{type(e).__name__}: {e}", "seconds": round(time.perf_counter() - t0, 1), "tail": ""}
        rows.append(row)
        ok = row["resolved"] == (kind == "gold")
        print(f"{'ok ' if ok else 'BAD'} {kind:<5} {task.instance_id:<24} resolved={row['resolved']} "
              f"exit={row['exit']} {row['seconds']}s {'' if ok else (row['error'] or '')[:150]}", flush=True)

    await asyncio.gather(*(one(t, k) for t in tasks for k in kinds))
    (out / "gold_check.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    bad = [r for r in rows if r["resolved"] != (r["kind"] == "gold")]
    summary = {"tasks": len(tasks), "checks": len(rows), "bad": len(bad),
               "gold_failed": sorted(r["instance_id"] for r in bad if r["kind"] == "gold"),
               "empty_passed": sorted(r["instance_id"] for r in bad if r["kind"] == "empty")}
    (out / "gold_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)
    return summary


async def grade_patches(sb, tasks_path: Path, snapshots_dir: Path, items, concurrency: int, out: Path):
    """Grades arbitrary patches the scorer's way. items: [{"instance_id", "label", "patch"}]. Used to score each
    best-of-N attempt on its own (the oracle a picker is measured against). Writes out/graded.jsonl."""
    from swegemma.config import EvalConfig
    from swegemma.deduplication import resolve_task_snapshot_paths
    from swegemma.harness.verification import verify_task
    from swegemma.models.task import load_tasks

    tasks = {t.instance_id: t for t in load_tasks(tasks_path)}
    out.mkdir(parents=True, exist_ok=True)
    cfg = EvalConfig(tasks_path=tasks_path, snapshots_dir=snapshots_dir, results_dir=out, submission_dir=out,
                     models={}, sandbox="subprocess", wheels_dir=sb.task_wheels)
    sem = asyncio.Semaphore(concurrency)
    rows = []

    async def one(it):
        task = tasks[it["instance_id"]]
        snap, base, pp = resolve_task_snapshot_paths(snapshots_dir, task.instance_id, task.repo)
        async with sem:
            t0 = time.perf_counter()
            try:
                r = await verify_task(sb, cfg, task, snap, base_snapshot_path=base, patch_path=pp,
                                      agent_patch=it["patch"], start_time=t0)
                row = {**{k: it[k] for k in ("instance_id", "label")}, "resolved": bool(r.resolved),
                       "exit": r.test_exit_code, "error": r.error, "seconds": round(time.perf_counter() - t0, 1)}
            except Exception as e:
                row = {**{k: it[k] for k in ("instance_id", "label")}, "resolved": False, "exit": None,
                       "error": f"{type(e).__name__}: {e}", "seconds": round(time.perf_counter() - t0, 1)}
        rows.append(row)
        print(f"{row['label']:<28} {row['instance_id']:<24} resolved={row['resolved']} {row['seconds']}s", flush=True)

    await asyncio.gather(*(one(it) for it in items if it["instance_id"] in tasks))
    (out / "graded.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(f"graded {len(rows)} patches, {sum(r['resolved'] for r in rows)} resolved", flush=True)
    return rows


async def repair_check(sb, tasks_path: Path, snapshots_dir: Path, ids, concurrency: int, out: Path, repair_src: str,
                       kinds=("gold", "empty"), repair_cmd="cd /workspace && python3 /tmp/repair.py /workspace"):
    """Environment-repair check. Per task and kind: set a sandbox up the way the harness sets up the agent's
    container, apply the gold patch (or nothing), run the repair script in it, capture the patch the way
    submit_patch does (git add -N, diff against the baseline, strip protected files), then grade that patch with
    verify_task. Gold + repair should resolve; empty + repair must not. Also records whether an existing test
    file runs in the session before and after the repair. Writes out/repair_check.jsonl."""
    from swegemma.config import EvalConfig
    from swegemma.deduplication import resolve_task_snapshot_paths
    from swegemma.harness.container_setup import (extract_snapshot, install_editable_package,
                                                  install_test_dependencies, setup_baseline_commit,
                                                  setup_container_wheels, setup_git_exclude,
                                                  setup_workspace_test_config)
    from swegemma.harness.verification import strip_protected_files_from_patch, verify_task
    from swegemma.models.task import load_tasks

    tasks = [t for t in load_tasks(tasks_path) if not ids or t.instance_id in set(ids)]
    out.mkdir(parents=True, exist_ok=True)
    cfg = EvalConfig(tasks_path=tasks_path, snapshots_dir=snapshots_dir, results_dir=out, submission_dir=out,
                     models={}, sandbox="subprocess", wheels_dir=sb.task_wheels)
    sem = asyncio.Semaphore(concurrency)
    rows = []

    def session(task, kind, snap, base, pp):
        sid = sb.start()
        try:
            setup_container_wheels(sb, sid, cfg)
            extract_snapshot(sb, sid, snap, patch_path=pp, base_snapshot_path=base)
            setup_git_exclude(sb, sid)
            install_editable_package(sb, sid)
            install_test_dependencies(sb, sid, task.repo, config=cfg)
            setup_workspace_test_config(sb, sid, repo=task.repo)
            setup_baseline_commit(sb, sid, "baseline")
            info = {}
            probe = next((f for f in task.test_files if sb._host_path(sid, "/workspace/" + f).is_file()), None)
            smoke = f"cd /workspace && python -m pytest {probe} -q -x -p no:cacheprovider 2>&1 | tail -1" if probe else None
            if smoke:
                info["session_before"] = sb.exec(sid, smoke, timeout=240).stdout.strip()[-200:]
            if kind == "gold":
                body = task.patch if task.patch.endswith("\n") else task.patch + "\n"
                sb._host_path(sid, "/tmp/gold.patch").write_text(body)
                r = sb.exec(sid, "cd /workspace && git apply --whitespace=nowarn /tmp/gold.patch")
                if r.exit_code != 0:
                    info["apply_error"] = (r.stderr or r.stdout)[-300:]
            sb._host_path(sid, "/tmp/repair.py").write_text(repair_src)
            r = sb.exec(sid, repair_cmd, timeout=240)
            info["repair_exit"] = r.exit_code
            info["repair_out"] = ((r.stdout or "") + (r.stderr or ""))[-1500:]
            if smoke:
                info["session_after"] = sb.exec(sid, smoke, timeout=240).stdout.strip()[-200:]
            sb.exec(sid, "cd /workspace && git add -N .")
            sb.exec(sid, "cd /workspace && (git diff --binary _swegemma_baseline 2>/dev/null || git diff --binary HEAD)"
                         " > /tmp/captured.patch")
            diff = sb._host_path(sid, "/tmp/captured.patch").read_text(errors="replace")
            info["raw_bytes"] = len(diff)
            if diff.strip():
                diff = strip_protected_files_from_patch(diff, extra_protected_paths=list(task.test_files or ()))
            info["patch_bytes"] = len(diff)
            info["patch_files"] = diff.count("diff --git")
            return diff, info
        finally:
            sb.stop(sid)

    async def one(task, kind):
        snap, base, pp = resolve_task_snapshot_paths(snapshots_dir, task.instance_id, task.repo)
        async with sem:
            t0 = time.perf_counter()
            info = {}
            try:
                diff, info = await asyncio.to_thread(session, task, kind, snap, base, pp)
                r = await verify_task(sb, cfg, task, snap, base_snapshot_path=base, patch_path=pp,
                                      agent_patch=diff, start_time=t0)
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": bool(r.resolved),
                       "exit": r.test_exit_code, "error": r.error, "seconds": round(time.perf_counter() - t0, 1),
                       "head": (r.test_output or "")[:1200], "tail": (r.test_output or "")[-2500:], **info}
            except Exception as e:
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": False, "exit": None,
                       "error": f"{type(e).__name__}: {e}", "seconds": round(time.perf_counter() - t0, 1),
                       "tail": "", **info}
        rows.append(row)
        ok = row["resolved"] == (kind == "gold")
        acted = "REPAIRED" in row.get("repair_out", "")
        print(f"{'ok ' if ok else 'BAD'} {kind:<5} {task.instance_id:<24} resolved={row['resolved']} "
              f"repair={'yes' if acted else 'no '} files={row.get('patch_files')} {row['seconds']}s "
              f"{'' if ok else (row['error'] or '')[:150]}", flush=True)

    await asyncio.gather(*(one(t, k) for t in tasks for k in kinds))
    (out / "repair_check.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    summary = {"tasks": len(tasks),
               "gold_resolved": sum(r["resolved"] for r in rows if r["kind"] == "gold"),
               "gold_failed": sorted(r["instance_id"] for r in rows if r["kind"] == "gold" and not r["resolved"]),
               "empty_passed": sorted(r["instance_id"] for r in rows if r["kind"] == "empty" and r["resolved"]),
               "repaired": sum("REPAIRED" in r.get("repair_out", "") for r in rows if r["kind"] == "gold")}
    (out / "repair_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)
    return summary


if __name__ == "__main__":
    import argparse
    import logging

    from scorer_sandbox import DockerSandbox, describe_sandbox, prepare_image_python  # same folder

    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", type=Path, required=True)
    ap.add_argument("--snapshots", type=Path, required=True)
    ap.add_argument("--wheels", type=Path, required=True, help="competition task wheels (the image's /wheels)")
    ap.add_argument("--docker-dir", type=Path, default=None, help="folder with imp.py and telnetlib.py")
    ap.add_argument("--sandbox-dir", type=Path, required=True, help="competition sandbox/ folder (setup.py)")
    ap.add_argument("--out", type=Path, default=Path("runs/gold_local"))
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--ids", nargs="*", default=[])
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    import os
    os.environ["KAGGLE_SANDBOX_DIR"] = str(a.sandbox_dir.resolve())
    py =prepare_image_python(a.wheels, a.docker_dir)
    sb = DockerSandbox(py, a.wheels)
    print(describe_sandbox(sb), flush=True)
    asyncio.run(gold_check(sb, a.tasks, a.snapshots, a.ids, a.concurrency, a.out))
