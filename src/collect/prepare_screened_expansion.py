"""Recompute the real pilot gate before freezing a new screened expansion batch."""
import argparse
import csv
import json
from pathlib import Path
import shutil
import tempfile

from evaluate_screened_pilot import evaluate, records, identity
from navigation_exclusions import Exclusions, require_resolved
from navigation_resume import read, write
from prepare_screened_pilot import prepare, protocol_check
from screening_common import sha
from expansion_policy import STRICT, POLICIES, gate_allowed, batch_size_allowed
from navigation_quarantine import compact_quarantine_valid

FROZEN_FIELDS = ("row", "row_sha256", "valid", "result", "selection", "quarantine")


def goal_complete(summary):
    return (summary.get("status") == "COMPLETE" and summary.get("selected_unique_issues", 0) >= 1000
            and all(k in summary and not summary[k] for k in
                    ("missing_shards", "backlog_pending", "integrity_errors", "benchmark_overlap")))


def validate_report(directory):
    directory = Path(directory); summary = read(directory/"summary.json")
    protocol_check(summary["retrieval_protocol"])
    rows = records(directory/"unique_issues.jsonl")
    unique = {identity(r): r for r in rows}
    if (summary["status"] != "COMPLETE" or any(summary[k] for k in
            ("missing_shards", "backlog_pending", "integrity_errors", "benchmark_overlap"))
            or len(unique) != len(rows) or not all(r["valid"] or compact_quarantine_valid(r,summary["retrieval_protocol"]) for r in rows)
            or any(r.get("quarantine") and not compact_quarantine_valid(r,summary["retrieval_protocol"]) for r in rows)
            or summary["raw_unique"] != len(rows) or summary["evaluated_unique"] != sum(r["valid"] for r in rows)
            or summary.get("quarantined_unique",0) != sum(bool(r.get("quarantine")) for r in rows)
            or summary["selected_unique_issues"] != sum(bool(r.get("selection")) for r in rows)):
        raise ValueError("expansion requires a complete validated global report")
    return summary, unique


def verify_gate(gate_directory, pilot_input, pilot_baseline, pilot_report, ranking, latest, gate_run, output,
                policy=STRICT):
    gate_directory, pilot_input, pilot_report, latest, output = map(Path,
        (gate_directory, pilot_input, pilot_report, latest, output))
    original = read(gate_directory/"scale_readiness.json")
    if not gate_allowed(original, policy):
        raise ValueError("HOLD: the real 50-repository pilot has not passed every scale gate")
    manifest = pilot_input/"pilot_manifest.json"
    expected = {"pilot_manifest_sha256": sha(manifest),
                "pilot_report_sha256": sha(pilot_report/"unique_issues.jsonl"),
                "pilot_inventory_sha256": sha(pilot_report/"inventory.csv"),
                "ranking_sha256": sha(Path(ranking)/"repository_ranking.jsonl")}
    if any(original.get(k) != v for k, v in expected.items()):
        raise ValueError("scale gate evidence checksum mismatch")
    metrics = read(gate_directory/"pilot_repository_metrics.json")
    reuse = output/"gate-reuse.json"
    write(reuse, {"repositories": [m["reuse"] for m in metrics]})
    recomputed = evaluate(manifest, pilot_baseline, pilot_report, ranking, [reuse], output/"gate-recomputed")
    # Compare the JSON representation stored in artifacts (including JSON object-key coercion).
    comparable = lambda value: json.loads(json.dumps({k: v for k, v in value.items() if k != "created_at"}))
    if not gate_allowed(recomputed, policy) or comparable(recomputed) != comparable(original):
        raise ValueError("scale gate does not reproduce from frozen pilot evidence")
    gate_summary, gate_rows = validate_report(pilot_report)
    latest_summary, latest_rows = validate_report(latest)
    if (latest_summary["retrieval_protocol"] != gate_summary["retrieval_protocol"]
            or not all(i in latest_rows and all(latest_rows[i].get(k) == row.get(k) for k in FROZEN_FIELDS)
                       for i, row in gate_rows.items())):
        raise ValueError("latest baseline lost or changed validated pilot/baseline rows")
    if latest_summary["selected_unique_issues"] >= 1000:
        raise ValueError("selected goal reached; stop expansion")
    return {"verified": True, "decision": original["decision"], "reasons": original["reasons"],
            "execution_policy": policy, "gate_run": str(gate_run),
            "input_digest": original["input_digest"], "scale_readiness_sha256": sha(gate_directory/"scale_readiness.json"),
            "baseline_sha256": sha(latest/"unique_issues.jsonl"),
            "baseline_inventory_sha256": sha(latest/"inventory.csv"),
            **expected}


def exclusion_union(previous, current):
    excluded = Exclusions([previous, current]); identities = {}
    for manifest in (previous, current):
        require_resolved(manifest)
        for row in manifest["repository_identities"]:
            rid = str(row["id"]); old = identities.get(rid, {})
            aliases = {row["full_name"], *row.get("aliases", []),
                       *([old["full_name"]] if old else []), *old.get("aliases", [])}
            identities[rid] = {**row, "aliases": sorted(aliases - {row["full_name"]})}
    combined = {**current, "excluded_repos": sorted(excluded), "excluded_repo_ids": sorted(excluded.ids),
                "repository_identities": list(identities.values()), "union_policy": "screening_union_latest_baseline"}
    require_resolved(combined)
    return combined


def processed_ids(report, rows=None):
    with (Path(report)/"inventory.csv").open(encoding="utf8", newline="") as stream:
        ids = {str(r["repo_id"]) for r in csv.DictReader(stream) if r["repo_id"] and r["collection_status"] != "unstarted"}
    return ids | {identity(r)[0] for r in (rows if rows is not None else records(Path(report)/"unique_issues.jsonl"))}


def check_batch(before, after, manifest):
    before, after = Path(before), Path(after)
    previous_summary, previous = validate_report(before)
    summary, current = validate_report(after)
    count = manifest["count"]; wanted = {str(r["repo_id"]) for r in manifest["repositories"]}
    if (len(wanted) != count or not batch_size_allowed(count, manifest.get("execution_policy", STRICT)) or manifest["quota"] != 10
            or manifest["baseline_sha256"] != sha(before/"unique_issues.jsonl")
            or manifest["baseline_inventory_sha256"] != sha(before/"inventory.csv")
            or previous_summary["retrieval_protocol"] != summary["retrieval_protocol"]
            or wanted & processed_ids(before, previous.values())
            or not all(i in current and all(current[i].get(k) == r.get(k) for k in FROZEN_FIELDS)
                       for i, r in previous.items())):
        raise ValueError("batch changed its frozen baseline, scope or retrieval protocol")
    new = [r for i, r in current.items() if i not in previous]
    if any(identity(r)[0] not in wanted for r in new):
        raise ValueError("batch produced identities outside its frozen scope")
    with (after/"inventory.csv").open(encoding="utf8", newline="") as stream:
        inventory = {r["repo_id"]: r for r in csv.DictReader(stream)}
    for rid in wanted:
        state = inventory.get(rid, {})
        if (state.get("collection_status") != "completed_scope" or int(state.get("pending", -1)) != 0
                or sum(identity(r)[0] == rid for r in new) > 10):
            raise ValueError("batch has an unresolved repository or exceeded quota")
    raw = len(new)
    return {"decision": "PASS" if 7*count <= raw <= 10*count else "HOLD", "repositories": count,
            "raw": raw, "mean_raw": raw/count, "evaluated": sum(r["valid"] for r in new),
            "quarantined": sum(bool(r.get("quarantine")) for r in new),
            "selected": sum(bool(r.get("selection")) for r in new),
            "global_selected": summary["selected_unique_issues"], "goal_reached": goal_complete(summary)}


def check_remaining(ranking, readiness, report):
    summary, rows = validate_report(report)
    if goal_complete(summary):
        return {"decision": "GOAL_REACHED", "selected": summary["selected_unique_issues"], "shortfall": 0}
    done = processed_ids(report, rows.values())
    projected = sum(r["conservative_raw"]*readiness["tier_bootstrap"].get(r["tier"], {}).get("q10", 0)
                    for r in records(Path(ranking)/"repository_ranking.jsonl")
                    if str(r["repo_id"]) not in done and r["tier"] != "Excluded")
    shortfall = 1000-summary["selected_unique_issues"]
    return {"decision": "PASS" if projected >= shortfall else "HOLD", "selected": summary["selected_unique_issues"],
            "remaining_conservative_selected": projected, "shortfall": shortfall}


def prepare_expansion(ranking, screening, frozen, baseline, baseline_input, gate_directory,
                      pilot_input, pilot_baseline, pilot_report, output, cache_provenance,
                      baseline_run, gate_run, batch_number=1, count=50, policy=STRICT, gate_ranking=None):
    output = Path(output)
    if output.exists() or not batch_size_allowed(count, policy) or batch_number < 1:
        raise ValueError("invalid expansion output or batch size/number")
    with tempfile.TemporaryDirectory(prefix="screened-expansion-", dir=output.parent) as temporary:
        working = Path(temporary)
        proof = verify_gate(gate_directory, pilot_input, pilot_baseline, pilot_report, gate_ranking or ranking,
                            baseline, gate_run, working, policy)
        proof["pilot_ranking_sha256"] = proof["ranking_sha256"]
        proof["pilot_input_digest"] = proof["input_digest"]
        proof["ranking_sha256"] = sha(Path(ranking)/"repository_ranking.jsonl")
        proof["input_digest"] = read(Path(ranking)/"screening_summary.json")["input_digest"]
        staged = working/"frozen"; shutil.copytree(frozen, staged)
        assigned = Path(baseline_input)/"assigned_repositories.json"
        if assigned.exists():
            shutil.copy2(assigned, staged/assigned.name)
        combined = exclusion_union(read(staged/"exclusions.json"), read(Path(baseline_input)/"exclusions.json"))
        write(staged/"exclusions.json", combined)
        result = prepare(ranking, screening, staged, output, cache_provenance, count=count,
                         scope="screened_expansion", baseline=baseline, baseline_run=baseline_run,
                         gate=proof, batch_id=f"expansion-screened-{batch_number:03d}")
        shutil.copytree(working/"gate-recomputed", output/"verified-scale-gate")
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("ranking", "screening", "frozen", "baseline", "baseline-input", "gate-directory",
                 "pilot-input", "pilot-baseline", "pilot-report", "output", "baseline-run", "gate-run"):
        p.add_argument("--"+name, required=True)
    p.add_argument("--cache-provenance", nargs="+", required=True)
    p.add_argument("--batch-number", type=int, default=1); p.add_argument("--count", type=int, default=50)
    p.add_argument("--execution-policy", choices=POLICIES, default=STRICT)
    p.add_argument("--gate-ranking")
    a = p.parse_args()
    result = prepare_expansion(a.ranking, a.screening, a.frozen, a.baseline, a.baseline_input,
        a.gate_directory, a.pilot_input, a.pilot_baseline, a.pilot_report, a.output, a.cache_provenance,
        a.baseline_run, a.gate_run, a.batch_number, a.count, a.execution_policy, a.gate_ranking)
    print(json.dumps({"status": "FROZEN", "scope": result["scope"], "count": result["count"]}))
