"""Small durable progress records; counts use repository ID and issue number."""
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from navigation_resume import read, write, selected_rows, validate_result
from navigation_quarantine import validate_quarantine

_validation_cache = {}
_snapshot_cache = {}
_quarantine_cache = {}


def quarantine_valid(directory):
    directory=Path(directory)
    if not (directory/"quarantine.json").exists():
        return False
    files=sorted(directory.glob("*.json"))
    if (directory/"snapshot.json").exists():
        files.append(directory.parent.parent/"snapshots"/Path(read(directory/"snapshot.json")["file"]).name)
    fingerprint=tuple((str(p),p.stat().st_size,p.stat().st_mtime_ns) for p in files if p.exists())
    key=str(directory.resolve())
    if _quarantine_cache.get(key,(None,))[0]!=fingerprint:
        _quarantine_cache[key]=(fingerprint,validate_quarantine(directory,snapshot_cache=_snapshot_cache)[0])
    return _quarantine_cache[key][1]


def result_valid(directory):
    directory = Path(directory)
    files = sorted(directory.glob("*.json")) + [directory / "paths.jsonl.gz"]
    if (directory / "snapshot.json").exists():
        files.append(directory.parent.parent / "snapshots" / Path(read(directory / "snapshot.json")["file"]).name)
    fingerprint = tuple((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in files if p.exists())
    key = str(directory.resolve())
    if _validation_cache.get(key, (None,))[0] != fingerprint:
        _validation_cache[key] = (fingerprint, validate_result(directory, snapshot_cache=_snapshot_cache)[0])
    return _validation_cache[key][1]


def now():
    return datetime.now(timezone.utc).isoformat()


class Progress:
    def __init__(self, root, shard):
        self.path = Path(root) / "progress.json"
        self.state = {"shard":shard, "run_id":os.getenv("GITHUB_RUN_ID"), "started_at":now()}
        self._logged_context = None
        self._logged_at = 0.0

    def update(self, stage, **details):
        if stage != self.state.get("stage"):
            self.state["stage_started_at"] = now()
            self.state.pop("embedding", None)
            self.state.pop("error", None)
        if stage in ("repository", "issue_start"):
            for field in ("graph_nodes", "graph_edges", "case", "raw_paths"):
                self.state.pop(field, None)
        self.state.update(details)
        self.state.update(stage=stage, updated_at=now())
        write(self.path, self.state)
        context = (stage, self.state.get("repo"), self.state.get("instance_id"))
        current = time.monotonic()
        if context != self._logged_context or current - self._logged_at >= 30:
            fields = [f"stage={stage}"]
            if self.state.get("repo_index") is not None:
                fields.append(f"repo={self.state['repo_index']}/{self.state['repos_assigned']}")
            if self.state.get("repo"):
                fields.append(self.state["repo"])
            if self.state.get("issue_number") is not None:
                fields.append(f"issue=#{self.state['issue_number']}")
            if stage == "collect_prs":
                fields.extend(f"{name}={self.state.get(key, 0)}" for name, key in
                              (("prs", "prs_inspected_repo"), ("accepted", "accepted_rows_repo")))
            embedding = self.state.get("embedding")
            if stage == "embedding" and embedding:
                fields.append(f"embedding={embedding['new_completed']}/{embedding['new_total']}")
                fields.append(f"cached={embedding['cache_hits']}")
            if self.state.get("error"):
                fields.append(f"error={self.state['error']}")
            print(f"[{self.state['updated_at']}] CRAWL " + " | ".join(fields), flush=True)
            self._logged_context, self._logged_at = context, current


def snapshot(root):
    root = Path(root)
    state = read(root / "progress.json") if (root / "progress.json").exists() else {}
    disk = shutil.disk_usage(root)
    prior = read(root / "progress_snapshot.json") if (root / "progress_snapshot.json").exists() else {}
    state.update(disk_total_bytes=disk.total, disk_used_bytes=disk.used, disk_free_bytes=disk.free,
                 peak_disk_used_bytes=max(disk.used, prior.get("peak_disk_used_bytes", 0)),
                 min_disk_free_bytes=min(disk.free, prior.get("min_disk_free_bytes", disk.free)))
    accepted, reports, results = [], [], []
    for repo in root.glob("repos/*"):
        if (repo / "repository.json").exists():
            from build_repository_inventory import reconcile_repository
            # Restore/inventory reconcile the complete audit. Heartbeats use committed checkpoints
            # and orphan issue rows, keeping large PR patches off the model runner's hot path.
            _, records, _, _, _ = reconcile_repository(repo,result_validator=lambda d:(result_valid(d),"cached progress validation"),read_audit=False)
            accepted.extend(r["row"] for r in records)
        path = repo / "collection_progress.json"
        if not path.exists():
            path = repo / "collection.json"
        if path.exists():
            c = read(path)
            accepted.extend(c.get("rows", []))
            reports.append(c)
    for p in root.glob("repos/*/issues/*/result.json"):
        if not result_valid(p.parent):
            continue
        r = read(p)
        r["restored"] = (p.parent / "restored.json").exists()
        results.append(r)
        if (p.parent / "issue.json").exists():
            accepted.append(read(p.parent / "issue.json"))
    selected = {r["instance_id"] for r in selected_rows(accepted)}
    unique = {}
    for r in sorted(results, key=lambda r:(r["instance_id"] not in selected, r["instance_id"])):
        if r["instance_id"] not in selected:
            continue
        unique.setdefault((r["repo_id"], r["issue_number"]), r)
    values = list(unique.values())
    quarantined={}
    from navigation_source_io import validated_ineligible
    ineligible={}
    for path in root.glob("repos/*/issues/*/quarantine.json"):
        if path.parent.name in selected and quarantine_valid(path.parent):
            q=read(path); quarantined[(q["repo_id"],q["issue_number"])]=q
    for path in root.glob('repos/*/issues/*/ineligible.json'):
        receipt=validated_ineligible(path.parent)
        if path.parent.name in selected and receipt:
            row=read(path.parent/'issue.json');ineligible[(row['repo_id'],row['issue_number'])]=receipt
    state.update(observed_at=now(), accepted_unique=len({(r["repo_id"],r["issue_number"]) for r in accepted}),
                 evaluated_unique=len(values), restored_unique=sum(r["restored"] for r in values),
                 quarantined_unique=len(quarantined),
                 ineligible_unique=len(ineligible),
                 new_unique=sum(not r["restored"] for r in values),
                 multihop_unique=sum(bool(r.get("multihop_eligible")) for r in values),
                 canonical_selected=sum(bool(r.get("canonical")) and r.get("enumeration_complete",False) for r in values),
                 selected_1_4_hops=sum(bool(r.get("canonical")) and r.get("enumeration_complete",False) for r in values),
                 pending_unique=max(0,len({(r["repo_id"],r["issue_number"]) for r in accepted})-len(values)-len(quarantined)-len(ineligible)),
                 prs_inspected=sum(c.get("prs_inspected",c.get("report",{}).get("prs_inspected",0)) for c in reports),
                 errors=len(list(root.glob("repos/*/repo_error.json")))+sum(not quarantine_valid(p.parent) and not validated_ineligible(p.parent) for p in root.glob("repos/*/issues/*/error.json")))
    if (root / "backlog_status.json").exists():
        state.update({k:v for k,v in read(root/"backlog_status.json").items() if k.startswith("backlog_")})
    write(root / "progress_snapshot.json", state)
    return state


def heartbeat(root, publish=False):
    try:
        state = snapshot(root)
        print("CRAWL HEARTBEAT " + json.dumps(state, sort_keys=True), flush=True)
        with (Path(root) / "progress_events.jsonl").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(state)+"\n")
        if publish and os.getenv("GITHUB_ACTIONS") == "true":
            helper = Path(__file__).with_name("navigation_publish_progress.cjs")
            subprocess.run(["node", str(helper), str(Path(root).resolve())], check=True, timeout=60)
        return state
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print("PROGRESS WARNING", type(exc).__name__, str(exc)[:180], flush=True)
        return None
