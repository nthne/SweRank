"""Repository-boundary disk guard. No deletion in the collector process."""
import json
import os
import shutil
import stat
import time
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

def remove_scratch(path, attempts=6):
    """Remove caller-owned scratch, including Windows read-only Git packs."""
    path = Path(path)

    def writable_retry(func, name, info):
        exc = info[1]
        if not isinstance(exc, PermissionError) or func not in (os.unlink, os.remove, os.rmdir):
            raise exc
        if os.path.islink(name):
            raise exc
        os.chmod(name, os.stat(name).st_mode | stat.S_IWRITE)
        func(name)

    for attempt in range(attempts):
        try:
            if path.is_symlink():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path, onerror=writable_retry)
            elif path.exists():
                try:
                    path.unlink()
                except PermissionError:
                    path.chmod(path.stat().st_mode | stat.S_IWRITE)
                    path.unlink()
            return
        except PermissionError:
            if attempt + 1 == attempts:
                raise
            time.sleep(min(2 ** attempt, 8))
