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
        print("WHEELS:", sb.exec(sid, "ls /wheels | head -5; ls /wheels | wc -l").stdout, flush=True)
        print("FASTAPI_WHEELS:", sb.exec(sid, "ls /wheels | grep -ci fastapi; ls /wheels | grep -i fastapi | head -3").stdout, flush=True)
        print("GLOB:", sb.exec(sid, "python3 -c 'import glob; print(len(glob.glob(\"/wheels/*.whl\")))'").stdout, flush=True)
        print("LISTDIR:", sb.exec(sid, "python3 -c 'import os; print(len([f for f in os.listdir(\"/wheels\") if f.endswith(\".whl\")]))'").stdout, flush=True)
        print("PYTHONS:", sb.exec(sid, "command -v python3; command -v python").stdout, flush=True)
        r = sb.exec(sid, "cd /workspace && python3 /tmp/fix_from_wheel.py", timeout=240)
        print("EXIT:", r.exit_code, flush=True)
        print("STDOUT:", r.stdout, flush=True)
        print("STDERR:", r.stderr[-3000:], flush=True)
        print("DIFF:", sb.exec(sid, "cd /workspace && git diff --stat").stdout, flush=True)
    finally:
        sb.stop(sid)

asyncio.run(main())
