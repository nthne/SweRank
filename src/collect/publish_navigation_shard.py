"""Validate/materialize on the runner holding raw, export a compact global reconciliation index."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
from build_repository_inventory import scan, build_inventory
from navigation_resume import read, write
from select_navigation_dataset import select


def publish(raw, selected, output, artifact, mode=None):
    raw, selected, output = Path(raw).resolve(), Path(selected).resolve(), Path(output).resolve()
    data = scan(raw)
    if len(data["roots"]) != 1:
        raise ValueError("publish one restored shard at a time")
    if output == raw or raw in output.parents:
        raise ValueError("index output must be outside raw")
    output.mkdir(parents=True, exist_ok=True)
    if mode == "backlog" and (not (raw/"backlog_status.json").exists() or not (raw/"resume_manifest.json").exists()):
        write(output/"selection_failure.json",{"error":"backlog restore/evaluation never started; refusing an empty completion index"})
        return False
    if mode in ("full","expansion") and not (raw/"progress.json").exists():
        write(output/"selection_failure.json",{"error":"collection never started; refusing an empty completion index"})
        return False
    failure = None
    try:
        selection = select(raw, selected)
    except (OSError, ValueError) as exc:
        failure = str(exc)
        selection = {"selected_unique_issues": 0, "integrity_errors": 1}
        write(output / "selection_failure.json", {"error": failure})
    baseline = build_inventory(raw, output / "inventory", selected=selected if not failure else None)
    selected_rows = {}
    if not failure:
        with (selected / "selected_issues.csv").open(encoding="utf8", newline="") as f:
            selected_rows = {(r["repo_id"], int(r["issue_number"])):r for r in csv.DictReader(f)}
    records = []
    for rec in data["records"]:
        row = rec["row"]
        value = {"row": row, "valid": rec["valid"], "reason": rec["reason"],
                 "row_sha256": hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest(),
                 "artifact": artifact, "artifact_path": str(rec["issue_dir"].relative_to(raw)),
                 "run_id": os.getenv("GITHUB_RUN_ID"),
                 "provenance": rec["provenance"]}
        if rec.get("quarantine"):
            value["quarantine"] = rec["quarantine"]
            value["raw_artifact"] = f"master-shard-{rec['config']['shard_index']}"
        if rec["identity"] in selected_rows:
            entry = selected_rows[rec["identity"]]
            dest = selected / entry["artifact_path"]
            value["selection"] = {"index": entry, "paths": read(dest / "selected_paths.json"),
                                  **read(dest / "selection.json")}
        if rec["valid"]:
            result = read(rec["issue_dir"] / "result.json")
            value["result"] = {k:result.get(k) for k in ("case", "target_rank", "raw_paths", "hop_counts", "canonical", "multihop_eligible")}
            if result["case"] == "target_missing":
                value["result"].update({k:result[k] for k in ("diagnostics", "graph_scope_exclusion")})
                value["result"]["snapshot_sha256"] = read(rec["issue_dir"] / "snapshot.json")["sha256"]
                value["raw_artifact"] = f"master-shard-{rec['config']['shard_index']}"
        records.append(value)
    (output / "instances.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf8")
    root, config = data["roots"][0], data["configs"][0]
    write(output / "index.json", {"config": config, "exclusions": read(root / "exclusions.json"),
          "baseline": baseline, "selection": selection, "error": failure, "artifact": artifact,
          "instances_sha256": hashlib.sha256((output / "instances.jsonl").read_bytes()).hexdigest(),
          "collection_complete": (root / "shard_complete.json").exists(),
          "backlog": read(root / "backlog_status.json") if (root / "backlog_status.json").exists() else None})
    return not failure and not baseline["integrity_errors"] and not baseline.get("processing_failures")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("raw", "selected", "output", "artifact"):p.add_argument("--" + name, required=True)
    p.add_argument("--mode",choices=("smoke","backlog","full","expansion"))
    a = p.parse_args()
    raise SystemExit(0 if publish(a.raw, a.selected, a.output, a.artifact,a.mode) else 1)
