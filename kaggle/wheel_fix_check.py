"""Grades patches produced by the wheel-fix skill, an empty control and the gold patch through verify_task.

    # 1. is the sandbox gradable at all? (CPU, free)
    .venv/bin/python kaggle/wheel_fix_check.py --tasks ... --ids a b c --kinds gold --out runs/wheel/g001
    # 2. does the skill fire and does it hold? (drop ids whose gold failed)
    .venv/bin/python kaggle/wheel_fix_check.py --tasks ... --ids a b c --out runs/wheel/w001

Read `gold_resolved` first: a task whose gold patch does not resolve says nothing about the skill.
"""
import asyncio, json, time
from pathlib import Path

SKILL = Path("submissions/pub_bf_t1k_wheel/skills/wheel-fix/scripts/fix_from_wheel.py").read_text()
KINDS = ("fix", "gold", "control")


async def check(sb, tasks_path, snapshots_dir, ids, concurrency, out, kinds=KINDS):
    from swegemma.config import EvalConfig
    from swegemma.deduplication import resolve_task_snapshot_paths
    from swegemma.harness.container_setup import (extract_snapshot, install_editable_package,
                                                  install_test_dependencies, setup_baseline_commit,
                                                  setup_container_wheels, setup_git_exclude,
                                                  setup_workspace_test_config)
    from swegemma.harness.verification import strip_protected_files_from_patch, verify_task
    from swegemma.models.task import load_tasks

    kinds = [k for k in KINDS if k in kinds]
    tasks = [t for t in load_tasks(tasks_path) if not ids or t.instance_id in set(ids)]
    out.mkdir(parents=True, exist_ok=True)
    cfg = EvalConfig(tasks_path=tasks_path, snapshots_dir=snapshots_dir, results_dir=out,
                     submission_dir=out, models={}, sandbox="subprocess", wheels_dir=sb.task_wheels)
    sem, rows = asyncio.Semaphore(concurrency), []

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
            if kind != "fix":
                info["stdout"] = info["head"] = "CAP" if kind == "control" else "GOLD"
                info["patch_bytes"] = 0
                return "", info
            sb._host_path(sid, "/tmp/fix_from_wheel.py").write_text(SKILL)
            issue = (getattr(task, "problem_statement", "") or getattr(task, "description", "") or "")
            (out.resolve() / f"issue-{sid}.txt").write_text(issue)
            wl = out.resolve() / f"wl-{sid}"
            wl.unlink(missing_ok=True)
            wl.symlink_to(sb._host_path(sid, "/wheels"))
            env = (f"WHEEL_FIX_REPO={sb._host_path(sid, '/workspace')} WHEEL_FIX_WHEELS={wl} "
                   f"WHEEL_FIX_NAMES_FILE={out.resolve()}/issue-{sid}.txt "
                   f"WHEEL_FIX_STATE={out.resolve()}/state-{sid}.json "
                   f"WHEEL_FIX_PATCH={out.resolve()}/patch-{sid}.patch "
                   f"WHEEL_FIX_MIN_SCORE={os.environ.get('MIN_SCORE', '0.3')} ")
            t1 = time.perf_counter()
            r = sb.exec(sid, f"cd /workspace && {env}python3 /tmp/fix_from_wheel.py", timeout=240)
            info["script_s"] = info["skill_seconds"] = round(time.perf_counter() - t1, 1)
            info["stderr"] = (r.stderr or "")[-400:]
            info["porcelain"] = (sb.exec(sid, "cd /workspace && git status --porcelain").stdout or "").strip()[:300]
            out_text = (r.stdout or "") + (r.stderr or "")
            info["stdout"] = out_text[-600:]
            info["head"] = (out_text.splitlines() or [""])[0][:120]
            info["files_before"] = len((sb.exec(sid, "cd /workspace && git diff --name-only").stdout or "").split())
            sb.exec(sid, "cd /workspace && git add -N .")
            sb.exec(sid, "cd /workspace && (git diff --binary _swegemma_baseline 2>/dev/null "
                         "|| git diff --binary HEAD) > /tmp/captured.patch")
            diff = sb._host_path(sid, "/tmp/captured.patch").read_text(errors="replace")
            if diff.strip():
                diff = strip_protected_files_from_patch(diff, extra_protected_paths=list(task.test_files or ()))
            info["patch_bytes"] = len(diff)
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
                agent_patch = diff if kind == "fix" else (task.patch if kind == "gold" else "")
                r = await verify_task(sb, cfg, task, snap, base_snapshot_path=base, patch_path=pp,
                                      agent_patch=agent_patch, start_time=t0)
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": bool(r.resolved),
                       "exit": r.test_exit_code, "error": r.error, "seconds": round(time.perf_counter() - t0, 1),
                       "tail": (r.test_output or "")[-1500:], **info}
            except Exception as e:
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": False, "exit": None,
                       "error": f"{type(e).__name__}: {e}", "seconds": round(time.perf_counter() - t0, 1),
                       "tail": "", **info}
        rows.append(row)
        ok = row["resolved"] == (kind != "control")
        print(f"{'ok ' if ok else 'BAD'} {kind:<7} {task.instance_id:<24} resolved={row['resolved']} "
              f"bytes={row.get('patch_bytes')} {row['seconds']}s script_s={row.get('script_s')} "
              f"{row.get('head', '')[:60]!r}", flush=True)

    await asyncio.gather(*(one(t, k) for t in tasks for k in kinds))
    (out / "wheel_fix_check.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def res(kind, only=()):
        return [r for r in rows if r["kind"] == kind and (not only or r["instance_id"] in set(only))]

    gold_bad = {r["instance_id"] for r in rows if r["kind"] == "gold" and not r["resolved"]}
    has_gold = any(r["kind"] == "gold" for r in rows)
    fix = res("fix", [i for i in {r["instance_id"] for r in rows} if i not in gold_bad])
    summary = {
        "tasks": len(tasks),
        "gold_resolved": sum(r["resolved"] for r in rows if r["kind"] == "gold"),
        "ungradable": sorted(gold_bad),
        "gradable": len({r["instance_id"] for r in rows} - gold_bad) if has_gold else None,
        "fix_resolved": sum(r["resolved"] for r in fix),
        "fix_hit": sum(1 for r in fix if str(r.get("head", "")).startswith("HIT")),
        "fix_miss": sum(1 for r in fix if str(r.get("head", "")).startswith("MISS")),
        "fix_failed": sorted(r["instance_id"] for r in fix if not r["resolved"]),
        "fix_failed_hit": sorted(r["instance_id"] for r in fix
                                 if str(r.get("head", "")).startswith("HIT") and not r["resolved"]),
        "control_resolved": sum(r["resolved"] for r in rows if r["kind"] == "control"),
    }
    (out / "wheel_fix_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)
    return summary


if __name__ == "__main__":
    import argparse, logging, os
    from scorer_sandbox import DockerSandbox, describe_sandbox, prepare_image_python

    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", type=Path, required=True)
    ap.add_argument("--snapshots", type=Path, required=True)
    ap.add_argument("--wheels", type=Path, required=True)
    ap.add_argument("--docker-dir", type=Path, default=None)
    ap.add_argument("--sandbox-dir", type=Path, required=True)
    ap.add_argument("--ids", nargs="*", default=[])
    ap.add_argument("--ids-from", type=Path, default=None)
    ap.add_argument("--kinds", nargs="*", default=list(KINDS), choices=list(KINDS))
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--out", type=Path, default=Path("runs/wheel_fix"))
    a = ap.parse_args()
    if a.ids_from:
        a.ids = json.loads(a.ids_from.read_text())
    logging.basicConfig(level=logging.WARNING)
    os.environ["KAGGLE_SANDBOX_DIR"] = str(a.sandbox_dir.resolve())
    py = prepare_image_python(a.wheels, a.docker_dir)
    sb = DockerSandbox(py, a.wheels)
    print(describe_sandbox(sb), flush=True)
    asyncio.run(check(sb, a.tasks, a.snapshots, a.ids, a.concurrency, a.out, a.kinds))