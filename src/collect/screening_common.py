"""Frozen screening inputs, budgeted successful-response cache and durable audit recovery."""
import base64
import csv
import hashlib
import json
import os
from pathlib import Path
import time
from datetime import datetime, timezone
from urllib.parse import quote

from navigation_exclusions import Exclusions, require_resolved
from navigation_resume import read, write, selected_rows
from sample_sweloc import api, RateLimitDeferred
from master_navigation_v2 import key

SCHEMA = "repository-screening-v1"
MODEL_REVISION = "745d2a06103a66d3cfa600aa52fc0d3523010daa"


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git_text_sha(path):
    """Git may check frozen text manifests out as CRLF on Windows; content stays LF-pinned."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def jsonl(path, rows):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf8")
    temporary.replace(path)


def inputs(directory, baseline, baseline_run, exclusions=None, expected_count=1400):
    directory, baseline = Path(directory), Path(baseline)
    meta = read(directory / "discovery_metadata.json")
    if meta["status"] != "COMPLETE":
        raise ValueError("discovery input is partial")
    required = {f"candidate_repositories_{meta['requested']}.txt",
                f"candidate_repositories_{meta['requested']}_urls.txt", "reserve_repositories.txt"}
    if not required <= meta["sha256"].keys():
        raise ValueError("missing candidate checksums")
    for name, checksum in meta["sha256"].items():
        if name == "resume_repositories.txt" and not (directory / name).exists():
            continue  # Historical resume queue is not part of the specified candidate input bundle.
        if Path(name).name != name or git_text_sha(directory / name) != checksum:
            raise ValueError("frozen discovery checksum mismatch")
    primary = (directory / f"candidate_repositories_{meta['requested']}.txt").read_text().splitlines()
    urls = (directory / f"candidate_repositories_{meta['requested']}_urls.txt").read_text().splitlines()
    reserve = (directory / "reserve_repositories.txt").read_text().splitlines()
    rows = read(directory / "candidate_metadata.json")
    names = primary + reserve
    if (len(primary) != meta["candidate_count"] or len(reserve) != meta["reserve_count"]
            or len(names) != expected_count or len(rows) != expected_count
            or len(set(names)) != expected_count or len({str(r["repo_id"]) for r in rows}) != expected_count
            or {r["repo"] for r in rows} != set(names) or len(urls) != len(primary)):
        raise ValueError("candidate identity/count mismatch")
    by_name = {r["repo"]: r for r in rows}
    if any(by_name[name]["url"] != url for name, url in zip(primary, urls)):
        raise ValueError("candidate URL mapping mismatch")
    for row in rows:
        if row["repo"] != row["repo"].lower() or row["url"].lower().rstrip("/") != "https://github.com/" + row["repo"]:
            raise ValueError("invalid verified repository URL/name")
        row["pool"] = "primary" if row["repo"] in set(primary) else "reserve"
    manifest = read(exclusions or directory / "exclusions.json")
    require_resolved(manifest); excluded = Exclusions([read(directory / "exclusions.json"), manifest])
    report = read(baseline / "summary.json")
    protocol = report["retrieval_protocol"]
    expected = dict(model_revision=MODEL_REVISION, embedding_max_tokens=2048, raw_depth=8,
                    max_functions=15000, path_safety_limit=0, protocol="typed-v2-full-source-v1")
    if any(protocol.get(k) != v for k, v in expected.items()):
        raise ValueError("baseline retrieval/graph protocol mismatch")
    graph_bytes = Path(__file__).with_name("typed_call_graph.py").read_bytes().replace(b"\r\n", b"\n")
    if protocol.get("graph_sha256") != hashlib.sha256(graph_bytes).hexdigest():
        raise ValueError("baseline graph implementation mismatch")
    if any(report[k] for k in ("missing_shards", "backlog_pending", "integrity_errors", "benchmark_overlap")):
        raise ValueError("baseline must have complete validated evaluations")
    with (baseline / "inventory.csv").open(encoding="utf8", newline="") as stream:
        inventory = list(csv.DictReader(stream))
    prior_ids = {r["repo_id"] for r in inventory if r["repo_id"] and r["collection_status"] != "unstarted"}
    prior_names = {r["repo"].lower() for r in inventory if r["collection_status"] != "unstarted"}
    provenance = {"schema": SCHEMA, "baseline_run": str(baseline_run), "candidate_count": expected_count,
                  "input_sha256": {p.name: git_text_sha(p) for p in (directory / "candidate_metadata.json",
                      directory / "discovery_metadata.json", directory / "exclusions.json")},
                  "tracked_text_hash_policy": "CRLF_to_LF_only; raw/artifact_bytes_unchanged",
                  "baseline_sha256": sha(baseline / "unique_issues.jsonl"),
                  "baseline_inventory_sha256": sha(baseline / "inventory.csv"),
                  "exclusions_sha256": key(manifest), "retrieval_protocol": protocol}
    return rows, excluded, prior_ids, prior_names, provenance, report


class BudgetExceeded(RateLimitDeferred):
    pass


class RequestBudget:
    def __init__(self, max_requests=1000, max_seconds=4200, path=None, cumulative=False):
        if max_requests < 0 or max_seconds <= 0:
            raise ValueError("invalid screening budget")
        self.maximum = max_requests; self.deadline = time.monotonic() + max_seconds
        self.calls = 0; self.hits = 0; self.path = Path(path) if path else None
        self.started_at = now()
        self.prior_calls = read(self.path).get("http_attempts_total", 0) if cumulative and self.path and self.path.exists() else 0
        self.prior_hits = read(self.path).get("cache_hits_total", 0) if cumulative and self.path and self.path.exists() else 0

    def persist(self):
        if self.path:
            write(self.path, {"started_at": self.started_at, "updated_at": now(),
                  "http_attempts": self.calls, "cache_hits": self.hits, "max_requests": self.maximum,
                  "http_attempts_total": self.prior_calls+self.calls, "cache_hits_total": self.prior_hits+self.hits})

    def hit(self):
        self.hits += 1
        self.persist()

    def before_request(self, url=None):
        if self.calls >= self.maximum or time.monotonic() >= self.deadline:
            raise BudgetExceeded("screening_request_or_time_budget")
        self.calls += 1
        self.persist()

    def check_time(self):
        if time.monotonic() >= self.deadline:
            raise BudgetExceeded("screening_time_budget")


class ScreeningClient:
    def __init__(self, root, budget, token=None, request=None):
        self.root = Path(root); self.budget = budget
        self.token = os.getenv("GITHUB_TOKEN", "") if token is None else token
        self.raw_request = request; self.frozen_prs = {}

    def request(self, url, token=None):
        self.budget.check_time()
        cached = self.root / "api_cache" / (key(url) + ".json")
        if cached.exists():
            saved = read(cached)
            if saved["schema"] != SCHEMA or saved["url"] != url:
                raise ValueError("API cache schema/key mismatch")
            self.budget.hit()
            value = saved["data"]
        else:
            if self.raw_request is None:
                value = api(url, self.token, on_attempt=self.budget.before_request)
            else:
                self.budget.before_request(url)
                value = self.raw_request(url, self.token)
            write(cached, {"schema": SCHEMA, "url": url, "fetched_at": now(), "data": value})
        if isinstance(value, dict) and url in self.frozen_prs:
            frozen = self.frozen_prs[url]
            if any(value.get(side, {}).get("sha") != frozen[side]["sha"] for side in ("base", "head")):
                raise RateLimitDeferred("frozen_pr_snapshot_changed; preserve pages and inspect")
        return value

    def pages(self, path, token, maximum, cache=None):
        for page in range(1, maximum + 1):
            self.budget.check_time()
            url = f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}"
            saved = Path(cache) / (key(url) + ".json") if cache else None
            if saved and saved.exists():
                value = read(saved); self.budget.hit()
            else:
                value = self.request(url)
                if not isinstance(value, list):
                    raise ValueError("incomplete/non-list GitHub page")
                if saved:
                    write(saved, value)
            if not isinstance(value, list):
                raise ValueError("invalid cached GitHub page")
            yield from value
            if len(value) < 100:
                return

    def source(self, repo, commit, filename, token):
        data = self.request(f"/repos/{repo}/contents/{quote(filename, safe='/')}?ref={quote(commit, safe='')}")
        if data.get("encoding") != "base64" or "content" not in data:
            raise ValueError("missing_or_incomplete_source")
        return base64.b64decode(data["content"]).decode("utf8", "replace")


def recover_audit(root):
    """Recover only a truncated final record, retaining the discarded bytes for audit."""
    root = Path(root); path = root / "pr_audit.jsonl"
    state = read(root / "collection_progress.json") if (root / "collection_progress.json").exists() else {}
    rows = list(state.get("rows", [])); done = set(state.get("processed_prs", []))
    audits = []
    if path.exists():
        payload = path.read_bytes(); lines = payload.splitlines(keepends=True); valid = b""
        for index, line in enumerate(lines):
            if not line.strip():
                valid += line; continue
            try:
                record = json.loads(line)
            except (ValueError, UnicodeError):
                if index != len(lines) - 1 or line.endswith(b"\n"):
                    raise ValueError("corrupt screening audit before final incomplete record")
                backup = path.with_name("pr_audit.truncated-" + hashlib.sha256(line).hexdigest()[:12])
                backup.write_bytes(line)
                temporary = path.with_suffix(".recovered.tmp"); temporary.write_bytes(valid); temporary.replace(path)
                break
            audits.append(record); valid += line
            done.add(record["pr_number"]); rows.extend(record.get("rows", []))
        else:
            if payload and not payload.endswith(b"\n"):
                temporary = path.with_suffix(".recovered.tmp")
                temporary.write_bytes(payload + b"\n"); temporary.replace(path)
    unique = {}
    for row in rows:
        instance = row["instance_id"]
        if instance in unique and unique[instance] != row:
            raise ValueError("conflicting frozen screening row")
        unique[instance] = row
    rejections = {}
    for audit in audits:
        if audit.get("status") == "rejected":
            reason = audit.get("reason", "unknown").split(":")[0]
            rejections[reason] = rejections.get(reason, 0) + 1
    state.update(rows=list(unique.values()), processed_prs=sorted(done), prs_inspected=len(done),
                 rejections={**state.get("rejections", {}), **rejections})
    if state["rows"] or done or (root / "collection_progress.json").exists():
        write(root / "collection_progress.json", state)
    return state, audits
