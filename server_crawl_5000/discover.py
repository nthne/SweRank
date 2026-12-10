"""Freeze a new, disjoint public Python repository batch using live GitHub search."""
import argparse
import csv
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src/collect"))
from discover_navigation_batch import partitions
from local_env import load_local_env
from navigation_exclusions import Exclusions, require_resolved
from navigation_resume import read, write
from sample_sweloc import api

REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def canonical(value):
    if not isinstance(value, str):
        return None
    value = value.strip().removeprefix("https://github.com/").rstrip("/")
    if value.endswith(".git"):
        value = value[:-4]
    return value.lower() if REPOSITORY.fullmatch(value) else None


def snapshot_existing(root, destination):
    """Read assignments, aliases, inventories and raw metadata, including ignored outputs."""
    root, destination = Path(root), Path(destination)
    args = ["rg", "--files", "--hidden", "--no-ignore",
            "-g", "!.git/**", "-g", "!.venv*/**", "-g", "!**/node_modules/**",
            "-g", "!work/**", "-g", "!outputs/count_prior/worktree/**",
            "-g", "!outputs/navigation-final-validation*/**",
            "-g", "!server_crawl_5000/**", "-g", "!**/__pycache__/**"]
    patterns = ["*candidate*.txt", "*repositories*.txt", "*repos*.txt", "*inventory*.csv",
                "candidate_metadata.json", "prior_repositories.json", "assigned_repositories.json",
                "repository.json", "exclusions*.json"]
    for pattern in patterns:
        args += ["-g", pattern]
    args += [name for name in ("manifests", "outputs", "audit_results", "datasets", "src/collect")
             if (root / name).exists()]
    if shutil.which("rg"):
        result = subprocess.run(args, cwd=root, text=True, capture_output=True)
        if result.returncode:
            raise ValueError("Existing repository scan failed: " + result.stderr[:2000])
        matched_files = result.stdout.splitlines()
    else:
        # Standalone servers and GitHub-hosted runners need no ripgrep installation.
        matched_files = []
        def fail_scan(error):
            raise error
        for name in ("manifests", "outputs", "audit_results", "datasets", "src/collect"):
            if not (root / name).is_dir():
                continue
            for current, directories, filenames in os.walk(root / name, onerror=fail_scan):
                kept = []
                for directory in directories:
                    relative = (Path(current) / directory).relative_to(root).as_posix()
                    if (directory in {".git", "node_modules", "__pycache__"}
                            or fnmatch.fnmatchcase(directory, ".venv*")
                            or relative == "outputs/count_prior/worktree"
                            or fnmatch.fnmatchcase(relative, "outputs/navigation-final-validation*")):
                        continue
                    kept.append(directory)
                directories[:] = kept
                matched_files.extend(str((Path(current) / name).relative_to(root)) for name in filenames
                                     if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns))
    names, ids, sources = set(), set(), []

    def add_name(value):
        name = canonical(value)
        if name:
            names.add(name)

    def walk(value):
        if isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for key in ("repo", "full_name", "repository", "repository_full_name"):
                add_name(value.get(key))
            for key in ("repo_names", "excluded_repos", "aliases"):
                for item in value.get(key, []):
                    add_name(item)
            rid = value.get("repo_id")
            if rid is None and canonical(value.get("full_name")):
                rid = value.get("id")
            if rid is not None:
                ids.add(str(rid))
            for key in ("repo_ids", "excluded_repo_ids"):
                ids.update(str(item) for item in value.get(key, []))
            for item in value.values():
                if isinstance(item, (dict, list)):
                    walk(item)

    for raw in sorted(matched_files):
        path = root / raw
        payload = path.read_bytes()
        if path.suffix == ".json":
            walk(json.loads(payload.decode("utf-8-sig")))
        elif path.suffix == ".csv":
            for row in csv.DictReader(payload.decode("utf-8-sig").splitlines()):
                walk(row)
        else:
            for line in payload.decode("utf-8-sig").splitlines():
                add_name(line)
        sources.append({"path": Path(raw).as_posix(), "sha256": hashlib.sha256(payload).hexdigest()})
    if not names or not ids:
        raise ValueError("Could not establish existing repository names and stable IDs")
    snapshot = {"repo_names": sorted(names), "repo_ids": sorted(ids), "sources": sources,
                "excluded_copies": ["outputs/count_prior/worktree", "outputs/navigation-final-validation*"],
                "created_at": datetime.now(timezone.utc).isoformat()}
    write(destination, snapshot)
    return snapshot


def encode_partition(part):
    return [value.isoformat() if isinstance(value, date) else value for value in part]


def decode_partition(part):
    lo, hi, first, last, small, large = part
    return lo, hi, date.fromisoformat(first), date.fromisoformat(last), small, large


def discover(folder=HERE, count=5000, max_stars=1685, request=api):
    folder = Path(folder)
    load_local_env()
    token = os.getenv("GITHUB_TOKEN")
    if not token:
        raise ValueError("Set GITHUB_TOKEN in .env or the terminal environment")
    os.environ.setdefault("SWERANK_API_INTERVAL", "4")
    checkpoint = folder / "discovery_checkpoint.json"
    if (folder / "validation.json").exists():
        raise ValueError("Batch already frozen; use a new folder for a new discovery")
    if checkpoint.exists():
        state = read(checkpoint)
        if state["requested"] != count or state["max_stars"] != max_stars:
            raise ValueError("Discovery checkpoint parameters differ")
        prior = read(folder / "prior_repositories.json")
        if state["prior_sha256"] != sha256(folder / "prior_repositories.json"):
            raise ValueError("Existing-repository snapshot changed during discovery")
    else:
        prior = snapshot_existing(ROOT, folder / "prior_repositories.json")
        origin = ROOT / "manifests/navigation-candidates-20261210/exclusions.json"
        manifest = read(origin)
        require_resolved(manifest)
        write(folder / "exclusions.json", manifest)
        first = encode_partition((100, max_stars, date(2007, 1, 1), datetime.now(timezone.utc).date(), 1, 150000))
        state = {"requested": count, "max_stars": max_stars, "queue": [[first, 1]], "accepted": {},
                 "audit": [], "rejections": {}, "prior_sha256": sha256(folder / "prior_repositories.json")}
        write(checkpoint, state)
    excluded = Exclusions([read(folder / "exclusions.json")])
    prior_names, prior_ids = set(prior["repo_names"]), set(prior["repo_ids"])
    rejected = Counter(state["rejections"])
    print(f"Excluding {len(prior_names)} prior names and {len(prior_ids)} prior IDs", flush=True)
    while state["queue"] and len(state["accepted"]) < count:
        encoded, page = state["queue"][0]
        part = decode_partition(encoded)
        lo, hi, first, last, small, large = part
        query = (f"language:Python is:public fork:false archived:false stars:{lo}..{hi} "
                 f"created:{first.isoformat()}..{last.isoformat()} size:{small}..{large}")
        url = "/search/repositories?" + urlencode({"q": query, "sort": "stars", "order": "desc", "per_page": 100, "page": page})
        response = request(url, token)
        observed = datetime.now(timezone.utc).isoformat()
        audit = {"query": query, "page": page, "at": observed, "total_count": response["total_count"],
                 "returned": len(response["items"]), "incomplete_results": response.get("incomplete_results", False)}
        state["audit"].append(audit)
        if response.get("incomplete_results"):
            write(checkpoint, state)
            raise ValueError("Incomplete GitHub search response; checkpoint retained, rerun to retry")
        state["queue"].pop(0)
        if response["total_count"] > 1000:
            state["queue"][0:0] = [[encode_partition(p), 1] for p in partitions(part)]
        else:
            for repo in response["items"]:
                rid, name = str(repo["id"]), repo["full_name"].lower()
                reason = None
                if rid in prior_ids or name in prior_names:
                    reason = "existing_repository"
                elif excluded.matches(rid, name):
                    reason = "benchmark_overlap"
                elif (repo.get("private") is not False or repo.get("fork") or repo.get("archived")
                      or repo.get("disabled") or not repo.get("has_issues") or repo.get("language") != "Python"
                      or repo.get("stargazers_count", 0) < 100 or repo.get("size", 150001) > 150000):
                    reason = "quality_gate"
                if reason:
                    rejected[reason] += 1
                    continue
                state["accepted"].setdefault(rid, {"repo_id": repo["id"], "repo": name, "url": repo["html_url"],
                    "stars": repo["stargazers_count"], "size": repo["size"], "language": repo["language"],
                    "private": repo["private"], "fork": repo.get("fork", False), "archived": repo.get("archived", False),
                    "disabled": repo.get("disabled", False), "has_issues": repo.get("has_issues"),
                    "open_issues_count": repo.get("open_issues_count", 0), "topics": repo.get("topics", []),
                    "partition": query, "discovered_at": observed})
                if len(state["accepted"]) >= count:
                    break
            if len(response["items"]) == 100 and page * 100 < response["total_count"]:
                state["queue"].insert(0, [encoded, page + 1])
        state["rejections"] = dict(rejected)
        write(checkpoint, state)
        print(f"Discovery {len(state['accepted'])}/{count}; query {len(state['audit'])}; stars {lo}..{hi}; page {page}", flush=True)
    rows = sorted(state["accepted"].values(), key=lambda row: (-row["stars"], row["repo"]))[:count]
    if len(rows) != count:
        raise ValueError(f"Only found {len(rows)}/{count}; checkpoint retained")
    names, ids = {row["repo"] for row in rows}, {str(row["repo_id"]) for row in rows}
    if len(names) != count or len(ids) != count or names & prior_names or ids & prior_ids:
        raise ValueError("Repository duplicate or overlap found")
    write(folder / "candidate_metadata.json", rows)
    write(folder / "discovery_audit.json", state["audit"])
    for filename, key in (("repositories.txt", "repo"), ("repository_urls.txt", "url")):
        (folder / filename).write_bytes("".join(row[key] + "\n" for row in rows).encode())
    files = ["repositories.txt", "repository_urls.txt", "candidate_metadata.json", "prior_repositories.json",
             "exclusions.json", "discovery_audit.json"]
    if (folder / "config.json").exists():
        files.append("config.json")
    validation = {"status": "COMPLETE", "scope": "candidate_discovery_only", "requested": count,
        "candidate_count": len(rows), "unique_repo_ids": len(ids), "unique_repo_names": len(names),
        "existing_name_overlap": len(names & prior_names), "existing_id_overlap": len(ids & prior_ids),
        "benchmark_overlap": sum(excluded.matches(row["repo_id"], row["repo"]) for row in rows),
        "prior_names": len(prior_names), "prior_ids": len(prior_ids), "prior_sources": len(prior["sources"]),
        "all_public": all(row["private"] is False for row in rows), "min_stars": min(row["stars"] for row in rows),
        "max_stars": max(row["stars"] for row in rows), "search_queries": len(state["audit"]),
        "incomplete_results_used": 0, "rejections": dict(rejected), "created_at": datetime.now(timezone.utc).isoformat(),
        "hash_policy": "SHA256 of UTF-8 file bytes with CRLF normalized to LF",
        "sampling": "descending star bands below the previous 1400-repository batch; not unbiased benchmark sampling",
        "sha256": {filename: sha256(folder / filename) for filename in files}}
    write(folder / "validation.json", validation)
    print(json.dumps(validation, indent=2), flush=True)
    return validation


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=5000)
    parser.add_argument("--max-stars", type=int, default=1685)
    args = parser.parse_args()
    discover(count=args.count, max_stars=args.max_stars)
