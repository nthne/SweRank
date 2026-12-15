"""Windows-friendly resumable crawl -> inventory -> selection -> report -> Git publication."""
import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src/collect"))
from local_env import load_local_env
from navigation_exclusions import Exclusions, require_resolved
from navigation_resume import candidates, read, write
from sample_sweloc import api
from sync_results import package, publish, git, remote_matches
from school_stream_control import remove_scratch


def now():
    return datetime.now(timezone.utc).isoformat()


def text_digest(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def validate_batch(folder=HERE):
    folder = Path(folder)
    config, validation = read(folder / "config.json"), read(folder / "validation.json")
    if validation["status"] != "COMPLETE" or validation["candidate_count"] != config["candidate_count"]:
        raise ValueError("Repository discovery has not completed")
    for name, expected in validation["sha256"].items():
        if Path(name).name != name or text_digest(folder / name) != expected:
            raise ValueError(f"Frozen input checksum mismatch: {name}")
    names = candidates(folder / "repositories.txt")
    rows = read(folder / "candidate_metadata.json")
    if len(names) != config["candidate_count"] or len(rows) != len(names):
        raise ValueError("Frozen candidate count differs from config.json")
    ids = {str(row["repo_id"]) for row in rows}
    if len(ids) != len(names) or {row["repo"] for row in rows} != set(names):
        raise ValueError("Duplicate or mismatched repository identities")
    prior = read(folder / "prior_repositories.json")
    if set(names) & set(prior["repo_names"]) or ids & set(prior["repo_ids"]):
        raise ValueError("Candidate overlaps a previous repository")
    manifest = read(folder / "exclusions.json")
    require_resolved(manifest)
    excluded = Exclusions([manifest])
    if any(excluded.matches(row["repo_id"], row["repo"]) or row.get("private") is not False for row in rows):
        raise ValueError("Candidate is private or overlaps benchmark exclusions")
    return config, names, rows


@contextlib.contextmanager
def exclusive_run(path):
    """OS-backed lock is released even when the previous process was killed or rebooted."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Another school crawl runner is already using this runtime folder") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def stop_process(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        # This PID belongs to the child created by execute(), including its Git children.
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        # Restricted Windows sessions may deny taskkill; the parent still owns this process handle.
        if process.poll() is None:
            process.terminate()
    else:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait()


def execute(command, runtime, seconds=None, min_free=None):
    """Keep the VS Code terminal and persistent log updated while bounding each attempt."""
    runtime = Path(runtime)
    runtime.mkdir(parents=True, exist_ok=True)
    module = command[2] if command[1] == "-u" else command[1]
    print(f"[{now()}] Starting {Path(module).name}", flush=True)
    temporary_root = runtime / "tmp"
    temporary_root.mkdir(exist_ok=True)
    attempt_tmp = Path(tempfile.mkdtemp(prefix="a-", dir=temporary_root))
    process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf8", errors="replace", env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1",
            "TEMP": str(attempt_tmp), "TMP": str(attempt_tmp), "TMPDIR": str(attempt_tmp)},
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        start_new_session=os.name != "nt")

    def relay():
        with (runtime / "pipeline.log").open("a", encoding="utf8") as log:
            for line in process.stdout:
                print(line, end="", flush=True)
                log.write(line)
                log.flush()

    reader = threading.Thread(target=relay, daemon=True)
    reader.start()
    try:
        if min_free is None:
            code = process.wait(timeout=seconds)
        else:
            deadline = None if seconds is None else time.monotonic()+seconds
            while True:
                if process.poll() is not None:
                    code = process.returncode; break
                if shutil.disk_usage(runtime).free < min_free:
                    print(f"[{now()}] DISK HARD STOP; retaining checkpoint", flush=True)
                    stop_process(process); code = 125; break
                if deadline is not None and time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command,seconds)
                time.sleep(1)
    except subprocess.TimeoutExpired:
        print(f"[{now()}] Attempt time budget reached; retaining checkpoint", flush=True)
        stop_process(process)
        code = 124
    except BaseException:
        stop_process(process)
        raise
    finally:
        reader.join(timeout=10)
        if not reader.is_alive():
            process.stdout.close()
        if attempt_tmp.resolve().parent != temporary_root.resolve():
            raise ValueError("Refusing to remove a temporary directory outside the runner temp root")
        try:
            remove_scratch(attempt_tmp)
        except OSError:
            print(f"Temporary files are still locked; kept at {attempt_tmp}", flush=True)
    return code


def collector_command(config, shard, runtime, config_only=False):
    command = [sys.executable, "-u", str(ROOT / "src/collect/master_navigation_v2.py"),
        "--repos-file", str(HERE / "repositories.txt"), "--exclusions", str(HERE / "exclusions.json"),
        "--output", str(Path(runtime) / "raw" / f"master-shard-{shard}"),
        "--model-revision", config["model_revision"], "--shard-index", str(shard),
        "--shard-count", str(config["shard_count"])]
    for name in ("max_issues_per_repo", "max_prs", "pr_pages", "min_stars", "max_size_kb", "max_functions",
                 "raw_depth", "embedding_max_tokens", "path_safety_limit"):
        command += ["--" + name.replace("_", "-"), str(config[name])]
    if config_only:
        command.append("--config-only")
    return command


def preflight(config, check_dependencies=True):
    if sys.version_info[:2] != (3, 11):
        raise ValueError("Use Python 3.11")
    if check_dependencies:
        print("Checking Python dependencies and GitHub API access...", flush=True)
        for module in ("numpy", "torch", "sentence_transformers", "transformers", "einops", "requests", "dotenv"):
            if importlib.util.find_spec(module) is None:
                raise ValueError(f"Missing dependency: {module}; run setup.ps1")
        # Import checks also catch incompatible transitive dependencies before a long crawl.
        import torch
        import sentence_transformers
        if not os.getenv("GITHUB_TOKEN"):
            raise ValueError("Set GITHUB_TOKEN in the repository .env")
        print(f"Environment: Python {sys.version.split()[0]}, torch {torch.__version__}, "
              f"sentence-transformers {sentence_transformers.__version__}; CPU collector", flush=True)
        budget = api("/rate_limit", os.environ["GITHUB_TOKEN"])
        print(f"GitHub core API remaining: {budget.get('resources', {}).get('core', {}).get('remaining', 'unknown')}", flush=True)
    git(ROOT, "fetch", config["remote"], config["branch"])
    git(ROOT, "push", "--dry-run", config["remote"], f"refs/remotes/{config['remote']}/{config['branch']}:{config['branch']}")
    print("Preflight passed: frozen 5000-repository input, dependencies and Git push access.", flush=True)


def progress_signature(shard):
    """Checkpoint content, not the heartbeat timestamp, determines whether work advanced."""
    rows = []
    for path in sorted(Path(shard).rglob("*")):
        if not path.is_file():
            continue
        if path.name in {"collection_progress.json", "collection.json", "complete.json", "result.json", "quarantine.json"}:
            rows.append((str(path.relative_to(shard)), path.read_bytes()))
        elif path.name in {"graph.json", "snapshot.json"}:
            rows.append((str(path.relative_to(shard)), text_digest(path)))
        elif path.name == "vectors.sqlite3" and "embedding_cache" in path.parts:
            try:
                with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as database:
                    committed = database.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
            except sqlite3.Error:
                committed = "unreadable"
            rows.append((str(path.relative_to(shard)), committed))
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def coverage(raw, names, metadata, shards):
    by_name = {row["repo"]: str(row["repo_id"]) for row in metadata}
    missing, mismatched = [], []
    for number, name in enumerate(sorted(names)):
        folder = Path(raw) / f"master-shard-{number % shards}" / "repos" / name.replace("/", "__")
        if not (folder / "complete.json").is_file() or not (folder / "repository.json").is_file():
            missing.append(name)
        elif str(read(folder / "repository.json")["id"]) != by_name[name]:
            mismatched.append(name)
    return {"assigned_repositories": len(names), "completed_repositories": len(names) - len(missing) - len(mismatched),
            "missing_repositories": missing, "identity_mismatches": mismatched}


def finalize(runtime, config, names, metadata):
    runtime = Path(runtime)
    history = runtime / "history" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for name in ("selected", "report", "inventory"):
        old = runtime / name
        if old.exists():
            history.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old), str(history / name))
    cli = [sys.executable, "-u", str(ROOT / "src/collect/crawl_navigation.py")]
    stages = [
        ["inventory", "--raw", str(runtime / "raw"), "--candidates", str(HERE / "repositories.txt"), "--output", str(runtime / "inventory")],
        ["select", "--raw", str(runtime / "raw"), "--selected", str(runtime / "selected")],
        ["report", "--raw", str(runtime / "raw"), "--selected", str(runtime / "selected"),
         "--output", str(runtime / "report"), "--expected-shards", str(config["shard_count"])],
        ["inventory", "--raw", str(runtime / "raw"), "--selected", str(runtime / "selected"),
         "--candidates", str(HERE / "repositories.txt"), "--output", str(runtime / "inventory")]]
    failure = None
    for stage in stages:
        code = execute(cli + stage, runtime)
        if code:
            failure = {"stage": stage[0], "exit_code": code}
            break
    scope = coverage(runtime / "raw", names, metadata, config["shard_count"])
    summary = read(runtime / "report/summary.json") if (runtime / "report/summary.json").exists() else {}
    complete = (not failure and summary.get("status") == "COMPLETE" and not scope["missing_repositories"]
                and not scope["identity_mismatches"] and summary.get("backlog_pending") == 0
                and summary.get("integrity_errors") == 0)
    status = {"status": "COMPLETE" if complete else "FAILED" if failure else "PARTIAL",
        "finished_at": now(), "pipeline_failure": failure, "coverage": scope, "summary": summary,
        "scope": "5000 new repositories, at most 200 eligible PRs and 10 accepted issues per repository",
        "model_revision": config["model_revision"], "embedding_device": "cpu",
        "groundtruth": "structural proxy labels; causal ground truth is unverified"}
    write(runtime / "run_status.json", status)
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true", help="Validate inputs, dependencies and Git push access without crawling")
    parser.add_argument("--publish-only", action="store_true", help="Retry the already-packaged publication without crawling or reprocessing")
    parser.add_argument("--finalize-only", action="store_true", help="Build and publish reports for the current checkpoint without crawling")
    parser.add_argument("--chunk-seconds", type=int, default=7200)
    parser.add_argument("--max-stalls", type=int, default=5, help="Stop retrying a shard after this many attempts with no checkpoint progress")
    parser.add_argument("--retry-seconds", type=int, default=300)
    args = parser.parse_args(argv)
    if sum((args.check_only, args.publish_only, args.finalize_only)) > 1:
        parser.error("Choose only one mode")
    if args.chunk_seconds < 60 or args.max_stalls < 1 or args.retry_seconds < 0:
        parser.error("Invalid retry or attempt budget")
    config, names, metadata = validate_batch()
    runtime = HERE / "runtime"
    runtime.mkdir(exist_ok=True)
    if (runtime / "streaming_protocol.json").exists():
        raise ValueError("Streaming mode owns this checkpoint. Use run_streaming.ps1; restore offloaded data elsewhere for final reporting.")
    load_local_env()
    os.environ.setdefault("SWERANK_API_INTERVAL", "4")
    # Return from a rate limit to the checkpoint loop, then retry after a pause.
    os.environ.setdefault("SWERANK_API_MAX_WAIT", "300")
    os.environ.setdefault("OMP_NUM_THREADS", "8")
    git_config_count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    os.environ[f"GIT_CONFIG_KEY_{git_config_count}"] = "core.longpaths"
    os.environ[f"GIT_CONFIG_VALUE_{git_config_count}"] = "true"
    os.environ["GIT_CONFIG_COUNT"] = str(git_config_count + 1)
    if not remote_matches(git(ROOT, "remote", "get-url", "--push", config["remote"], capture=True), config["repository"]):
        raise ValueError("origin must point to nthne/SweRank")
    git(ROOT, "var", "GIT_AUTHOR_IDENT", capture=True)
    if not args.publish_only:
        preflight(config, check_dependencies=not args.finalize_only)
    if args.check_only:
        print("No crawl started.")
        return 0
    # Preflight allowed an initial sign-in; unattended child processes must not wait for prompts.
    os.environ["GIT_TERMINAL_PROMPT"] = "0"
    os.environ["GCM_INTERACTIVE"] = "never"
    with exclusive_run(runtime / "runner.lock"):
        state_path = runtime / "state.json"
        state = read(state_path) if state_path.exists() else {
            "run_id": "school-5000-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "started_at": now(),
            "source_commit": git(ROOT, "rev-parse", "HEAD", capture=True)}
        write(state_path, state)
        if args.publish_only:
            if not state.get("export") or not (runtime / state["export"] / "archive.json").exists():
                raise ValueError("No prepared export exists. Use --finalize-only first.")
            sha = publish(ROOT, runtime, runtime / state["export"], state["run_id"], config)
            state.update(published_commit=sha, published_at=now())
            write(state_path, state)
            print(f"Published to main: {sha}")
            return 0
        if not args.finalize_only and not os.getenv("GITHUB_TOKEN"):
            raise ValueError("Set GITHUB_TOKEN in .env before crawling")
        protocol = {"config": config, "candidates_sha256": text_digest(HERE / "repositories.txt"),
            "exclusions_sha256": text_digest(HERE / "exclusions.json"),
            "collector_sha256": text_digest(ROOT / "src/collect/master_navigation_v2.py"),
            "graph_sha256": text_digest(ROOT / "src/collect/typed_call_graph.py")}
        if (runtime / "protocol.json").exists() and read(runtime / "protocol.json") != protocol:
            raise ValueError("Frozen runtime protocol changed; restore the original code/config before resuming")
        write(runtime / "protocol.json", protocol)
        for shard in range(config["shard_count"]):
            if execute(collector_command(config, shard, runtime, config_only=True), runtime):
                raise ValueError("Cannot initialize or validate shard configuration")
        if not args.finalize_only:
            for shard in range(config["shard_count"]):
                folder = runtime / "raw" / f"master-shard-{shard}"
                stalls = 0
                while not (folder / "shard_complete.json").exists():
                    before = progress_signature(folder)
                    code = execute(collector_command(config, shard, runtime), runtime, args.chunk_seconds)
                    if code == 124:
                        write(folder / "shard_timeout.json", {"status": "incomplete_time_budget", "seconds": args.chunk_seconds})
                    if (folder / "shard_complete.json").exists():
                        break
                    stalls = stalls + 1 if progress_signature(folder) == before else 0
                    state.update(current_shard=shard, last_exit_code=code, consecutive_stalls=stalls, updated_at=now())
                    write(state_path, state)
                    if stalls >= args.max_stalls:
                        print(f"Shard {shard} needs attention after {stalls} attempts without progress; continuing other shards.")
                        break
                    time.sleep(args.retry_seconds)
        status = finalize(runtime, config, names, metadata)
        export_relative = "exports/" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        # A finalized run is immutable in Git. A later resume receives a new publication ID.
        state.setdefault("base_run_id", state["run_id"])
        publication_id = state["base_run_id"] + "-" + datetime.now(timezone.utc).strftime("%m%d%H%M%S%f")
        state.update(run_id=publication_id, export=export_relative, pipeline_status=status["status"], updated_at=now())
        write(state_path, state)
        package(runtime, runtime / export_relative, config["archive_part_mib"] * 1024 * 1024)
        sha = publish(ROOT, runtime, runtime / export_relative, publication_id, config)
        state.update(published_commit=sha, published_at=now())
        write(state_path, state)
        print(f"Pipeline {status['status']}; results pushed to main at {sha}")
        return 0 if status["status"] == "COMPLETE" else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8", errors="replace")
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Stopped. Checkpoints retained. Run run.ps1 again to resume.", file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        print(f"Runner stopped: {exc}\nAll local checkpoints/exports retained. Retry --publish-only after a Git/network failure.", file=sys.stderr)
        raise SystemExit(1)
