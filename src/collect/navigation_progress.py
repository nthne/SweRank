"""Small durable progress records; counts use repository ID and issue number."""
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from navigation_resume import read, write, selected_rows


def now():
    return datetime.now(timezone.utc).isoformat()


class Progress:
    def __init__(self, root, shard):
        self.path = Path(root) / "progress.json"
        self.state = {"shard":shard, "run_id":os.getenv("GITHUB_RUN_ID"), "started_at":now()}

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


def snapshot(root):
    root = Path(root)
    state = read(root / "progress.json") if (root / "progress.json").exists() else {}
    accepted, reports, results = [], [], []
    for repo in root.glob("repos/*"):
        path = repo / "collection_progress.json"
        if not path.exists():
            path = repo / "collection.json"
        if path.exists():
            c = read(path)
            accepted.extend(c.get("rows", []))
            reports.append(c)
    for p in root.glob("repos/*/issues/*/result.json"):
        r = read(p)
        r["restored"] = (p.parent / "restored.json").exists()
        results.append(r)
        if (p.parent / "issue.json").exists():
            accepted.append(read(p.parent / "issue.json"))
    selected = {r["instance_id"] for r in selected_rows(accepted)}
    unique = {}
    for r in sorted(results, key=lambda r:(r["instance_id"] not in selected, r["instance_id"])):
        unique.setdefault((r["repo_id"], r["issue_number"]), r)
    values = list(unique.values())
    state.update(observed_at=now(), accepted_unique=len({(r["repo_id"],r["issue_number"]) for r in accepted}),
                 evaluated_unique=len(values), restored_unique=sum(r["restored"] for r in values),
                 new_unique=sum(not r["restored"] for r in values),
                 multihop_unique=sum(bool(r.get("multihop_eligible")) for r in values),
                 prs_inspected=sum(c.get("prs_inspected",c.get("report",{}).get("prs_inspected",0)) for c in reports),
                 errors=len(list(root.glob("repos/*/repo_error.json")))+len(list(root.glob("repos/*/issues/*/error.json"))))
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
