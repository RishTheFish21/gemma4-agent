import asyncio, os
from pathlib import Path
from scorer_sandbox import DockerSandbox, describe_sandbox, prepare_image_python
from swegemma.config import EvalConfig
from swegemma.deduplication import resolve_task_snapshot_paths
from swegemma.harness.container_setup import (extract_snapshot, install_editable_package,
    install_test_dependencies, setup_baseline_commit, setup_container_wheels,
    setup_git_exclude, setup_workspace_test_config)
from swegemma.models.task import load_tasks

TASK = "fastapi_15661"
SRC = Path("submissions/main31b/skills/wheel-fix/scripts/fix_from_wheel.py").read_text()

async def main():
    os.environ["KAGGLE_SANDBOX_DIR"] = str(Path("data/competition/sandbox").resolve())
    sb = DockerSandbox(prepare_image_python(Path("data/competition/wheels"), None),
                       Path("data/competition/wheels"))
    print(describe_sandbox(sb), flush=True)
    task = next(t for t in load_tasks(Path("data/competition/tasks.jsonl")) if t.instance_id == TASK)
    snap, base, pp = resolve_task_snapshot_paths(Path("data/competition/snapshots"), TASK, task.repo)
    cfg = EvalConfig(tasks_path=Path("data/competition/tasks.jsonl"),
                     snapshots_dir=Path("data/competition/snapshots"), results_dir=Path("runs/probe"),
                     submission_dir=Path("runs/probe"), models={}, sandbox="subprocess",
                     wheels_dir=sb.task_wheels)
    sid = sb.start()
    try:
        setup_container_wheels(sb, sid, cfg); extract_snapshot(sb, sid, snap, patch_path=pp, base_snapshot_path=base)
        setup_git_exclude(sb, sid); install_editable_package(sb, sid)
        install_test_dependencies(sb, sid, task.repo, config=cfg)
        setup_workspace_test_config(sb, sid, repo=task.repo); setup_baseline_commit(sb, sid, "baseline")
        sb._host_path(sid, "/tmp/fix_from_wheel.py").write_text(SRC)
        print("REWRITTEN ls (not proof):", sb.exec(sid, "ls /wheels | wc -l").stdout, flush=True)
        Path("runs/probe").mkdir(parents=True, exist_ok=True)
        wl = Path("runs/probe").resolve() / f"wl-{sid}"
        wl.unlink(missing_ok=True)
        wl.symlink_to(sb._host_path(sid, "/wheels"))
        print("LINK:", wl, "->", os.readlink(wl), "dir:", os.path.isdir(wl), flush=True)
        env = f"WHEEL_FIX_REPO={sb._host_path(sid, '/workspace')} WHEEL_FIX_WHEELS={wl} "
        print("SCRIPT-SIDE:", sb.exec(sid, f"cd /workspace && {env}python3 -c 'import os;"
                                          f" print(os.path.isdir(os.environ[\"WHEEL_FIX_WHEELS\"]),"
                                          f" len(os.listdir(os.environ[\"WHEEL_FIX_WHEELS\"])))'").stdout, flush=True)
        r = sb.exec(sid, f"cd /workspace && {env}python3 /tmp/fix_from_wheel.py", timeout=240)
        print("EXIT:", r.exit_code, flush=True)
        print("STDOUT:", r.stdout, flush=True)
        pf = Path("/tmp/wheel_fix.patch")
        print("PATCH:", (pf.read_text()[:3000] if pf.exists() else "(none)"), flush=True)
        print("STDERR:", r.stderr[-3000:], flush=True)
        print("DIFF:", sb.exec(sid, "cd /workspace && git diff HEAD --stat").stdout, flush=True)
    finally:
        sb.stop(sid)

asyncio.run(main())
