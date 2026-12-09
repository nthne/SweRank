"""Globally reconcile small validated shard indexes, leaving snapshots in selected artifacts."""
import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from build_repository_inventory import identity
from navigation_exclusions import Exclusions
from navigation_resume import CONFIG_KEYS, read, write
from navigation_quarantine import compact_quarantine_valid


def aggregate(root, output, expected=20, baseline=None):
    root, output = Path(root).resolve(), Path(output).resolve()
    if root == output or root in output.parents:
        raise ValueError("aggregate output must be outside index inputs")
    files = sorted(root.rglob("index.json"))
    if not files:raise ValueError("no shard indexes")
    indexes = [read(p) for p in files]
    configs = [v["config"] for v in indexes]
    protocols = {tuple(c.get(k) for k in CONFIG_KEYS if k != "shard_index") +
                 (c.get("candidate_digest"), c.get("protocol"), c.get("graph_sha256")) for c in configs}
    if len(protocols) != 1:raise ValueError("incompatible shard protocols")
    shards = [c["shard_index"] for c in configs]
    if len(set(shards)) != len(shards) or any(c["shard_count"] != expected for c in configs):
        raise ValueError("duplicate shard or unexpected shard_count")
    excluded = Exclusions(v["exclusions"] for v in indexes)
    groups, errors = defaultdict(list), []
    for p, index in zip(files, indexes):
        payload = (p.parent / "instances.jsonl").read_bytes()
        if hashlib.sha256(payload).hexdigest() != index["instances_sha256"]:
            raise ValueError("shard index checksum mismatch")
        shard_records = [json.loads(line) for line in payload.decode("utf8").splitlines()]
        by_instance = {r["row"]["instance_id"]: r["row"] for r in shard_records}
        if index.get("error") or index["baseline"]["integrity_errors"]:
            errors.append({"artifact": index["artifact"], "kind": "inventory_integrity",
                           "error": index.get("error") or "inventory integrity errors"})
        for failure in index["baseline"].get("processing_failures", []):
            row = by_instance.get(failure.get("instance_id"), {})
            errors.append({**failure, "artifact": index["artifact"], "kind": "processing_failure",
                           **{k: row[k] for k in ("repo", "repo_id", "issue_number", "base_commit") if k in row},
                           "max_functions": index["config"]["max_functions"]})
        for rec in shard_records:
            if rec.get("quarantine") and not compact_quarantine_valid(rec, index["config"]):
                raise ValueError("invalid quarantine audit in shard index")
            if excluded.matches(rec["row"]["repo_id"], rec["row"]["repo"]):
                raise ValueError("benchmark overlap in published index")
            groups[identity(rec["row"])].append(rec)
    retrieval_keys = ("schema", "model", "model_revision", "embedding_max_tokens", "raw_depth", "max_functions", "path_safety_limit", "protocol", "graph_sha256")
    retrieval_protocol = {k:configs[0].get(k) for k in retrieval_keys}
    prior_summary = None
    if baseline:
        baseline = Path(baseline)
        prior_summary = read(baseline / "summary.json")
        if prior_summary.get("retrieval_protocol") != retrieval_protocol or prior_summary.get("integrity_errors", 0):
            raise ValueError("baseline retrieval protocol mismatch or integrity errors")
        for line in (baseline / "unique_issues.jsonl").read_text(encoding="utf8").splitlines():
            rec = json.loads(line)
            if rec.get("quarantine") and not compact_quarantine_valid(rec, retrieval_protocol):
                raise ValueError("invalid quarantine audit in baseline")
            if excluded.matches(rec["row"]["repo_id"], rec["row"]["repo"]):
                raise ValueError("baseline benchmark overlap after exclusion union")
            groups[identity(rec["row"])].append(rec)
    unique = []
    for ident, records in sorted(groups.items()):
        records.sort(key=lambda r: (r["row"].get("pr_merged_at") or "~", r["row"]["pr_number"],
                                   r["row"]["instance_id"], not r["valid"], r["artifact"]))
        chosen = records[0]
        copies = [r for r in records if r["row"]["instance_id"] == chosen["row"]["instance_id"]]
        if len({r["row_sha256"] for r in copies}) > 1:
            errors.append({"identity": ident, "error": "conflicting frozen input for canonical instance"})
            continue
        chosen={**chosen,"provenance":[{**p,"artifact":r["artifact"],"run_id":r.get("run_id")}
                                      for r in records for p in r.get("provenance",[])]}
        unique.append(chosen)
    chosen = [r for r in unique if r["valid"] and r.get("selection")]
    rows, paths, canonicals = [], [], []
    for rec in chosen:
        selection = rec["selection"]
        rows.append({**selection["index"], "artifact": rec["artifact"],"artifact_run_id":rec.get("run_id")})
        paths.extend({**p, "artifact": rec["artifact"],"artifact_run_id":rec.get("run_id")} for p in selection["paths"])
        canonicals.append({**selection["canonical"], "artifact": rec["artifact"],"artifact_run_id":rec.get("run_id")})
    missing = sorted(set(range(expected)) - set(shards))
    quarantined = [r for r in unique if r.get("quarantine")]
    pending = sum(not r["valid"] and not r.get("quarantine") for r in unique)
    summary = {"status": "FAILED" if errors else "PARTIAL" if missing or pending or not all(i["collection_complete"] for i in indexes) else "COMPLETE",
               "scope": "bounded_collection_and_evaluation", "expected_shards": expected, "missing_shards": missing,
               "raw_unique": len(unique), "evaluated_unique": sum(r["valid"] for r in unique), "backlog_pending": pending,
               "quarantined_unique": len(quarantined),
               "selected_unique_issues": len(chosen), "selected_paths": len(paths),
               "informative_training_issues": sum(int(r["informative_states"]) > 0 for r in rows),
               "canonical_hop_distribution": dict(Counter(p["hops"] for p in canonicals)),
               "processing_errors": sum(e.get("kind") == "processing_failure" for e in errors),
               "case_distribution": dict(Counter(r["case"] for r in rows)), "integrity_errors": len(errors),
               "evaluated_case_distribution":dict(Counter(r["result"]["case"] for r in unique if r["valid"])),
               "raw_paths":sum(r["result"].get("raw_paths",0) or 0 for r in unique if r["valid"]),
               "duplicate_identities":sum(len(records)-1 for records in groups.values()),
               "goal": 1000, "goal_reached": len(chosen) >= 1000 and not errors,
               "shortfall": max(0, 1000 - len(chosen)), "benchmark_overlap": 0,
               "artifact_layout": "download selected artifacts into separate shard directories; artifact/path columns resolve copies"}
    summary["retrieval_protocol"] = retrieval_protocol
    summary["baseline_used"] = bool(baseline)
    if prior_summary and prior_summary.get("missing_shards"):
        summary["status"] = "PARTIAL" if not errors else "FAILED"
        summary["baseline_missing_shards"] = prior_summary["missing_shards"]
    output.mkdir(parents=True, exist_ok=True)
    write(output / "summary.json", summary); write(output / "errors.json", errors)
    (output/"quarantined_issues.jsonl").write_text("".join(json.dumps({"quarantine":r["quarantine"],"artifact":r["artifact"],"artifact_run_id":r.get("run_id"),"artifact_path":r.get("artifact_path")})+"\n" for r in quarantined),encoding="utf8")
    fields = ["repo", "repo_id", "issue_number", "issue_url", "instance_id", "case", "entry_rank", "target_rank", "hops",
              "eligible_paths", "informative_states", "path", "function_links", "artifact_path", "artifact","artifact_run_id"]
    with (output / "selected_issues.csv").open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader(); w.writerows(rows)
    for name, values in (("selected_paths", paths), ("canonical_paths", canonicals), ("unique_issues", unique)):
        (output / (name + ".jsonl")).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in values), encoding="utf8")
    inventory = {}
    inventory_files = [p.parent / "inventory/inventory.csv" for p in files]
    if baseline:inventory_files.append(baseline / "inventory.csv")
    for file in inventory_files:
        if not file.exists():continue
        with file.open(encoding="utf8", newline="") as f:
            for row in csv.DictReader(f):
                key = row["repo_id"] or row["repo"]
                if key not in inventory or row["collection_status"] == "completed_scope":inventory[key] = row
    for row in inventory.values():
        repo_issues = [r for r in unique if str(r["row"]["repo_id"]) == row["repo_id"]]
        row.update(raw=len(repo_issues), evaluated=sum(r["valid"] for r in repo_issues),
                   quarantined=sum(bool(r.get("quarantine")) for r in repo_issues),
                   pending=sum(not r["valid"] and not r.get("quarantine") for r in repo_issues), selected=sum(bool(r.get("selection")) and r["valid"] for r in repo_issues))
    fields_inventory = ["repo_id", "repo", "url", "raw", "evaluated", "pending", "quarantined", "selected", "prs_inspected", "collection_status",
                        "collection_stop_reason", "all_history_complete", "evaluation_status", "provenance"]
    with (output / "inventory.csv").open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields_inventory); w.writeheader(); w.writerows(inventory.values())
    for name, predicate in {
        "completed_repositories": lambda r:r["collection_status"] == "completed_scope",
        "partial_repositories": lambda r:r["collection_status"] == "partial",
        "inspected_repositories": lambda r:int(r["prs_inspected"]) > 0,
        "repos_with_issues": lambda r:int(r["raw"]) > 0,
        "no_eligible_repositories": lambda r:r["collection_status"] == "completed_scope" and not int(r["raw"]),
        "unstarted_repositories": lambda r:r["collection_status"] == "unstarted",
    }.items():
        (output / (name + ".txt")).write_text("".join(r["repo"] + "\n" for r in sorted(inventory.values(),key=lambda r:r["repo"]) if predicate(r)),encoding="utf8")
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True); p.add_argument("--output", required=True)
    p.add_argument("--expected-shards", type=int, default=20)
    p.add_argument("--baseline")
    a = p.parse_args(); result = aggregate(a.root, a.output, a.expected_shards, a.baseline)
    print(json.dumps(result, indent=2))
    if result["status"] == "FAILED":
        import sys
        for failure in read(Path(a.output)/"errors.json"):
            print("AGGREGATE ERROR "+json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
