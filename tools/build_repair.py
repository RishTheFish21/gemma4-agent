"""Assemble the single-file environment-repair script from bundle_src/env_repair.

    .venv/bin/python -I tools/build_repair.py            # writes dist/env_repair/repair.py and repair_shims.py (no dependency unpacking)

repair_src.py is the logic; shims/ holds the stand-in modules and packages it writes into a workspace.
A skill script has to be one file, so the stand-ins are embedded as strings.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "bundle_src" / "env_repair"


def build(vendor: bool = True, record: bool = True) -> str:
    shims: dict = {p.stem: p.read_text() for p in sorted((SRC / "shims").glob("*.py"))}
    for d in sorted(p for p in (SRC / "shims").iterdir() if p.is_dir() and (p / "__init__.py").is_file()):
        shims[d.name] = {str(f.relative_to(d)): f.read_text() for f in sorted(d.rglob("*.py"))}  # a package
    src = (SRC / "repair_src.py").read_text()
    marker = "SHIMS = {}  # @@SHIMS@@"
    assert marker in src
    body = "SHIMS = {\n" + "".join(f"    {k!r}: {v!r},\n" for k, v in shims.items()) + "}  #"
    out = src.replace(marker, body, 1)
    if not vendor:
        assert out.count("\nVENDOR = True") == 1
        out = out.replace("\nVENDOR = True", "\nVENDOR = False", 1)
    if not record:
        assert out.count("\nRECORD = True") == 1
        out = out.replace("\nRECORD = True", "\nRECORD = False", 1)
    compile(out, "repair.py", "exec")
    return out


if __name__ == "__main__":
    import sys
    for name, vendor in (("repair.py", True), ("repair_shims.py", False)):
        if "--no-vendor" in sys.argv and vendor:
            continue
        dst = ROOT / "dist" / "env_repair" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(build(vendor))
        print(f"wrote {dst} ({dst.stat().st_size} bytes)")
