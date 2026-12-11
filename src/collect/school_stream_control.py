"""Repository-boundary disk guard. No deletion in the collector process."""
import json
import os
import shutil
from pathlib import Path

def archived_names():
    path = Path(os.environ["SWERANK_STREAM_LEDGER"])
    return set(json.loads(path.read_text(encoding="utf8")).get("repos", {})) if path.exists() else set()

def boundary(dest, index, repo):
    # This is checked after scratch cleanup and before a new repository is opened.
    runtime = Path(os.environ["SWERANK_STREAM_LEDGER"]).parent
    threshold = int(os.environ["SWERANK_STREAM_BYTES"])
    reserve = int(os.environ["SWERANK_FREE_BYTES"])
    total = sum(p.stat().st_size for p in (runtime/"raw").rglob("*") if p.is_file())
    if total >= threshold or shutil.disk_usage(runtime).free < reserve:
        print(f"OFFLOAD BOUNDARY raw_bytes={total} free_bytes={shutil.disk_usage(runtime).free}", flush=True)
        (dest/"offload_requested.json").write_text(json.dumps({"repo":repo,"index":index}), encoding="utf8")
        return True
    return False
