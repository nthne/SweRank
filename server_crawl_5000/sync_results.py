"""Package complete crawl outputs and publish only the explicit run folder to main."""
import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OMITTED = {"embedding_cache", "graph_cache", "source_cache", "pr_pages"}


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def save(path, value):
    """Atomically persist JSON, retrying transient Windows sharing violations.

    Never unlink/truncate the previous receipt to work around a locked target.
    A unique sibling temp also avoids a stale fixed-name .tmp after interruption.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2).encode("utf8")
    with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent,
                                     prefix=path.name+".", suffix=".tmp",
                                     delete=False) as temporary:
        temporary.write(payload)
        temporary.flush()
        os.fsync(temporary.fileno())
        staged = Path(temporary.name)
    for attempt in range(10):
        try:
            os.replace(staged, path)
            return
        except PermissionError as exc:
            if attempt == 9:
                raise PermissionError(
                    f"Atomic JSON replace failed for {path}; previous file and staged receipt retained at {staged}"
                ) from exc
            print(f"JSON REPLACE RETRY {attempt+1}/9 {path.name}", flush=True)
            time.sleep(min(2 ** attempt, 8))


class PartWriter:
    """Stream an archive to bounded binary volumes; never buffer the entire dataset."""
    def __init__(self, folder, limit):
        self.folder, self.limit = Path(folder), limit
        if limit < 1:
            raise ValueError("Part size must be positive")
        self.parts, self.stream, self.used = [], None, 0

    def write(self, data):
        total = len(data)
        data = memoryview(data)
        while data:
            if self.stream is None or self.used == self.limit:
                if self.stream:
                    self.stream.close()
                filename = f"dataset.tar.gz.part{len(self.parts) + 1:05d}"
                self.parts.append(filename)
                self.stream = (self.folder / filename).open("wb")
                self.used = 0
            amount = min(len(data), self.limit - self.used)
            self.stream.write(data[:amount])
            self.used += amount
            data = data[amount:]
        return total

    def flush(self):
        if self.stream:
            self.stream.flush()

    def close(self):
        if self.stream:
            self.stream.close()


def package(runtime, export, part_bytes=48 * 1024 * 1024):
    runtime, export = Path(runtime), Path(export)
    if export.exists():
        raise ValueError("Use a new export folder; never overwrite a prepared publication")
    export.mkdir(parents=True)
    parts = PartWriter(export, part_bytes)
    file_count, source_bytes = 0, 0
    try:
        with gzip.GzipFile(fileobj=parts, mode="wb", mtime=0, compresslevel=6) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|") as archive:
                for top in ("raw", "selected", "report", "inventory"):
                    base = runtime / top
                    if not base.exists():
                        continue
                    for current, directories, files in os.walk(base):
                        directories[:] = sorted(name for name in directories if name not in OMITTED)
                        for name in sorted(files):
                            path = Path(current) / name
                            if path.is_symlink() or name.endswith((".tmp", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm")):
                                continue
                            if name == ".env" or name.startswith(".env."):
                                raise ValueError("Refusing to include an environment file in a dataset archive")
                            archive.add(path, arcname=path.relative_to(runtime).as_posix(), recursive=False)
                            file_count += 1
                            source_bytes += path.stat().st_size
                for name in ("state.json", "protocol.json", "run_status.json", "pipeline.log"):
                    path = runtime / name
                    if path.exists():
                        archive.add(path, arcname=name, recursive=False)
    finally:
        parts.close()
    metadata = {"format": "concatenated gzip-compressed tar volumes", "source_files": file_count,
        "source_bytes": source_bytes, "omitted_rebuildable_cache_directories": sorted(OMITTED),
        "parts": [{"name": name, "bytes": (export / name).stat().st_size, "sha256": digest(export / name)}
                  for name in parts.parts]}
    save(export / "archive.json", metadata)
    for source, target in (("run_status.json", "run_status.json"), ("report/summary.json", "summary.json"),
                           ("selected/summary.json", "selection_summary.json"),
                           ("selected/selected_issues.csv", "selected_issues.csv"),
                           ("inventory/inventory.csv", "repository_inventory.csv")):
        path = runtime / source
        if path.exists():
            shutil.copy2(path, export / target)
    (export / "README.md").write_text(
        "# School crawl output\n\nRead `run_status.json` and `summary.json` first. "
        "Only a run with status COMPLETE has finished the full pipeline.\n\n"
        "The archive contains raw issue/PR records, graphs, rankings, paths, source snapshots, "
        "selected features/labels, inventory and reports. Rebuildable caches are omitted.\n\n"
        "Restore from the repository root:\n\n"
        "```powershell\npython server_crawl_5000/sync_results.py --restore "
        f"server_crawl_5000/runs/{json.loads((runtime / 'state.json').read_text(encoding='utf8'))['run_id']} "
        "--output outputs/school-5000-restored\n```\n", encoding="utf8")
    return metadata


def git(root, *args, capture=False):
    result = subprocess.run(["git", *args], cwd=root, text=True, encoding="utf8", errors="replace",
                            stdout=subprocess.PIPE if capture else None, stderr=subprocess.PIPE if capture else None)
    if result.returncode:
        detail = result.stderr.strip() if capture else "see Git output above"
        raise RuntimeError(f"git {args[0]} failed: {detail}")
    return result.stdout.strip() if capture else ""


def remote_matches(url, repository):
    return url in (f"https://github.com/{repository}.git", f"https://github.com/{repository}",
                   f"git@github.com:{repository}.git", f"ssh://git@github.com/{repository}.git")


def publish(repository_root, runtime, export, run_id, config, pause=time.sleep):
    """Fetch/rebase in a detached worktree; never stage the caller's working tree or force push."""
    root, runtime, export = Path(repository_root), Path(runtime), Path(export)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run_id):
        raise ValueError("Invalid run ID")
    remote, branch = config["remote"], config["branch"]
    url = git(root, "remote", "get-url", "--push", remote, capture=True)
    if not remote_matches(url, config["repository"]):
        raise ValueError("Push remote does not match config.json")
    git(root, "var", "GIT_AUTHOR_IDENT", capture=True)
    git(root, "fetch", remote, branch)
    worktree = runtime / "publisher"
    if worktree.exists():
        # A failed publication remains available locally; finish its pending commit first.
        git(worktree, "rev-parse", "--is-inside-work-tree", capture=True)
    else:
        git(root, "worktree", "add", "--detach", str(worktree), f"{remote}/{branch}")

    destination = worktree / "server_crawl_5000" / "runs" / run_id
    destination.mkdir(parents=True, exist_ok=True)
    allowed = {(destination / path.name).relative_to(worktree).as_posix(): path
               for path in export.iterdir() if path.is_file()}
    ready_path = (destination / "publication.json").relative_to(worktree).as_posix()
    ready = {"status": "READY", "run_id": run_id,
        "run_status": json.loads((export / "run_status.json").read_text(encoding="utf8"))["status"],
        "archive_manifest_sha256": digest(export / "archive.json")}
    # A power failure may have interrupted the previous add/commit. Recover only exact export files.
    dirty = git(worktree, "diff", "HEAD", "--name-only", capture=True).splitlines()
    for name in dirty:
        target = worktree / name
        if name == ready_path:
            if json.loads(target.read_text(encoding="utf8")) != ready:
                raise ValueError("Interrupted publication marker differs from the prepared export")
        elif name not in allowed or digest(target) != digest(allowed[name]):
            raise ValueError("Publisher worktree contains unrelated or conflicting changes")
        git(worktree, "add", "--force", "--", name)
    if dirty:
        git(worktree, "commit", "-m", f"Resume interrupted school crawl publication {run_id}")

    def push_pending():
        for attempt in range(5):
            try:
                git(worktree, "fetch", remote, branch)
                git(worktree, "rebase", f"{remote}/{branch}")
                git(worktree, "push", remote, f"HEAD:{branch}")
                return
            except RuntimeError:
                # No overwrite or force push. A content conflict needs human attention.
                merge = git(worktree, "rev-parse", "--git-path", "rebase-merge", capture=True)
                if Path(merge).exists() or (worktree / merge).exists():
                    raise RuntimeError("Publication rebase conflict; run output and worktree retained")
                if attempt == 4:
                    raise
                pause(min(60, 5 * 2 ** attempt))

    push_pending()
    # Each archive part is pushed in a small commit, below GitHub's per-file and push limits.
    # Publish the manifest last so an interrupted transfer is never presented as ready.
    files = sorted(export.glob("dataset.tar.gz.part*"))
    files += sorted(path for path in export.iterdir() if path.is_file() and path not in files)
    for path in files:
        target = destination / path.name
        if target.exists():
            if digest(target) != digest(path):
                raise ValueError(f"Existing published file differs: {target.name}")
            tracked = git(worktree, "ls-files", "--", target.relative_to(worktree).as_posix(), capture=True)
            if tracked:
                continue
        else:
            shutil.copy2(path, target)
        relative = target.relative_to(worktree).as_posix()
        git(worktree, "add", "--force", "--", relative)
        git(worktree, "commit", "-m", f"Store school crawl {run_id}: {path.name}")
        push_pending()
    save(destination / "publication.json", ready)
    relative = (destination / "publication.json").relative_to(worktree).as_posix()
    git(worktree, "add", "--force", "--", relative)
    changed = git(worktree, "status", "--porcelain", capture=True)
    if changed:
        git(worktree, "commit", "-m", f"Finish school crawl publication {run_id}")
    push_pending()
    local_sha = git(worktree, "rev-parse", "HEAD", capture=True)
    remote_sha = git(worktree, "ls-remote", remote, f"refs/heads/{branch}", capture=True).split()[0]
    if local_sha != remote_sha:
        # Another writer may have advanced main after our push. Prove our commit remains reachable.
        git(worktree, "fetch", remote, branch)
        git(worktree, "merge-base", "--is-ancestor", local_sha, f"{remote}/{branch}")
    return local_sha


class PartReader(io.RawIOBase):
    def __init__(self, paths):
        self.paths, self.stream = iter(paths), None

    def readable(self):
        return True

    def readinto(self, buffer):
        while True:
            if self.stream is None:
                path = next(self.paths, None)
                if path is None:
                    return 0
                self.stream = path.open("rb")
            count = self.stream.readinto(buffer)
            if count:
                return count
            self.stream.close()
            self.stream = None

    def close(self):
        if self.stream:
            self.stream.close()
        super().close()


def restore(source, output):
    source, output = Path(source), Path(output).resolve()
    if output.exists():
        raise ValueError("Restore output must not already exist")
    metadata = json.loads((source / "archive.json").read_text(encoding="utf8"))
    paths = []
    for row in metadata["parts"]:
        name = row["name"]
        if not re.fullmatch(r"dataset\.tar\.gz\.part\d{5}", name):
            raise ValueError("Unsafe archive part name")
        path = source / name
        if path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]:
            raise ValueError(f"Archive checksum mismatch: {name}")
        paths.append(path)
    output.mkdir(parents=True)
    with PartReader(paths) as raw, io.BufferedReader(raw) as stream:
        with tarfile.open(fileobj=stream, mode="r|gz") as archive:
            for member in archive:
                name = PurePosixPath(member.name)
                if (name.is_absolute() or ".." in name.parts or "\\" in member.name
                        or ":" in member.name or not member.isfile()):
                    raise ValueError(f"Unsafe archive member: {member.name}")
                target = output.joinpath(*name.parts)
                if not target.resolve().is_relative_to(output):
                    raise ValueError("Archive path escapes restore output")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    print(f"Restored and checksum-verified dataset: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    restore(args.restore, args.output)
