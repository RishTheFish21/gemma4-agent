"""Write <snapshots>/../snapshot_heads.json: each snapshot tarball's HEAD commit, read without extracting.

Task base_commit values often aren't in the snapshots (their history was re-imported), so this is how archived
gate sandboxes (revs.txt) are matched back to tasks.
    .venv/bin/python -I tools/snapshot_heads.py data/competition/snapshots
"""
import glob
import json
import os
import re
import sys
import tarfile

snap_dir = sys.argv[1]
heads = {}
for tgz in sorted(glob.glob(os.path.join(snap_dir, "*.tgz"))):
    with tarfile.open(tgz) as tf:
        text = ""
        for m in tf.getmembers():  # the branch reflog's last entry is HEAD's commit
            if re.search(r"(^|/)\.git/logs/refs/heads/", m.name) and m.isfile():
                text = tf.extractfile(m).read().decode(errors="ignore")
                break
        shas = [s for s in re.findall(r"\b[0-9a-f]{40}\b", text) if set(s) != {"0"}]
        heads[os.path.basename(tgz)[:-4]] = shas[-1] if shas else None
out = os.path.join(os.path.dirname(os.path.abspath(snap_dir)), "snapshot_heads.json")
json.dump(heads, open(out, "w"), indent=0)
print(f"{sum(1 for v in heads.values() if v)}/{len(heads)} heads -> {out}")
