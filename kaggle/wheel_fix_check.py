"""Grades patches produced by the wheel-fix skill, and an empty control, through verify_task.

    .venv/bin/python kaggle/wheel_fix_check.py --tasks data/competition/tasks.jsonl \
      --snapshots data/competition/snapshots --wheels data/competition/wheels \
      --sandbox-dir data/competition/sandbox --ids a b c --concurrency 2 --out runs/wheel_fix/w001
"""
import asyncio, json, time
from pathlib import Path

SKILL = Path("submissions/main31b/skills/wheel-fix/scripts/fix_from_wheel.py").read_text()


async def check(sb, tasks_path, snapshots_dir, ids, concurrency, out):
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
            sb._host_path(sid, "/tmp/fix_from_wheel.py").write_text(SKILL)
            if kind == "control":
                (out.resolve() / f"state-{sid}.json").write_text('{"hits": 999}')
            info = {}
            wl = out.resolve() / f"wl-{sid}"
            wl.unlink(missing_ok=True)
            wl.symlink_to(sb._host_path(sid, "/wheels"))
            env = (f"WHEEL_FIX_REPO={sb._host_path(sid, '/workspace')} WHEEL_FIX_WHEELS={wl} "
                   f"WHEEL_FIX_STATE={out.resolve()}/state-{sid}.json "
                   f"WHEEL_FIX_PATCH={out.resolve()}/patch-{sid}.patch ")
            r = sb.exec(sid, f"cd /workspace && {env}python3 /tmp/fix_from_wheel.py", timeout=240)
            info["stdout"] = ((r.stdout or "") + (r.stderr or ""))[-600:]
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
                r = await verify_task(sb, cfg, task, snap, base_snapshot_path=base, patch_path=pp,
                                      agent_patch=diff, start_time=t0)
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": bool(r.resolved),
                       "exit": r.test_exit_code, "error": r.error, "seconds": round(time.perf_counter() - t0, 1),
                       "tail": (r.test_output or "")[-1500:], **info}
            except Exception as e:
                row = {"instance_id": task.instance_id, "kind": kind, "resolved": False, "exit": None,
                       "error": f"{type(e).__name__}: {e}", "seconds": round(time.perf_counter() - t0, 1),
                       "tail": "", **info}
        rows.append(row)
        ok = row["resolved"] == (kind == "fix")
        print(f"{'ok ' if ok else 'BAD'} {kind:<7} {task.instance_id:<24} resolved={row['resolved']} "
              f"bytes={row.get('patch_bytes')} {row['seconds']}s {row['stdout'][:60]!r}", flush=True)

    await asyncio.gather(*(one(t, k) for t in tasks for k in ("fix", "control")))
    (out / "wheel_fix_check.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    fix = [r for r in rows if r["kind"] == "fix"]
    summary = {"tasks": len(tasks), "fix_resolved": sum(r["resolved"] for r in fix),
               "control_resolved": sum(r["resolved"] for r in rows if r["kind"] == "control"),
               "fix_failed": sorted(r["instance_id"] for r in fix if not r["resolved"])}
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
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--out", type=Path, default=Path("runs/wheel_fix"))
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    os.environ["KAGGLE_SANDBOX_DIR"] = str(a.sandbox_dir.resolve())
    py = prepare_image_python(a.wheels, a.docker_dir)
    sb = DockerSandbox(py, a.wheels)
    print(describe_sandbox(sb), flush=True)
    asyncio.run(check(sb, a.tasks, a.snapshots, a.ids, a.concurrency, a.out))