"""Report repository-level pilot yield and a conservative, fail-closed scale decision."""
import argparse
import csv
import json
from pathlib import Path
import random
from collections import Counter

from navigation_resume import read, write, selected_rows
from prepare_screened_pilot import HANDOFF, protocol_check
from screening_common import now, sha


def records(path):
    return [json.loads(s) for s in Path(path).read_text(encoding="utf8").splitlines() if s]


def identity(rec):
    row = rec["row"]
    return str(row["repo_id"]), row["issue_number"]


def reuse_receipt(raw, output):
    raw = Path(raw); items = []
    for marker in sorted(raw.glob("repos/*/screening_handoff.json")):
        root = marker.parent; frozen = read(marker)
        # A bounded chunk may stop before the repository is visited.
        checkpoint = next((root/name for name in ("collection.json", "collection_progress.json")
                           if (root/name).is_file()), None)
        state = read(checkpoint) if checkpoint is not None else {"rows": []}
        if not isinstance(state.get("rows"), list):
            raise ValueError("Malformed collection checkpoint: " + str(checkpoint))
        rows = list(selected_rows(state["rows"]))
        counters = read(root/"pilot_api_attempts.json") if (root/"pilot_api_attempts.json").exists() else {}
        timings = [read(p) for p in root.glob("issues/*/evaluation_runtime.json")]
        prior = set(frozen["canonical_instance_ids"])
        retained = {r["instance_id"] for r in state["rows"]}
        items.append({"repo_id": frozen["repo_id"], "schema": frozen["schema"],
                      "input_digest": frozen["input_digest"], "confirmed_from_cache": len(prior),
                      "cached_rows_retained": checkpoint is not None and prior <= retained,
                      "receipt_state": "verified_checkpoint" if checkpoint is not None else "checkpoint_missing",
                      "checkpoint_source": checkpoint.name if checkpoint is not None else None,
                      "canonical_from_cache": sum(r["instance_id"] in prior for r in rows),
                      "incremental_raw": sum(r["instance_id"] not in prior for r in rows),
                      "pilot_http_attempts": counters.get("http_attempts_total", 0),
                      "pilot_cache_hits": counters.get("cache_hits_total", 0),
                      "timed_evaluations": len(timings),
                      "evaluation_wall_seconds": sum(t["wall_seconds"] for t in timings),
                      "evaluation_process_cpu_seconds": sum(t["process_cpu_seconds"] for t in timings),
                      "artifact_bytes": sum(p.stat().st_size for p in root.rglob("*") if p.is_file()),
                      "rejections": state.get("rejections", {}),
                      "cache_artifact": frozen["cache_artifact"]})
    write(output, {"schema": HANDOFF, "repositories": items})
    return items


def bootstrap_yield(metrics, draws=5000, seed=20261207):
    """Resample whole repositories, including zero-yield repositories."""
    if not metrics:
        return {"q10": 0, "q50": 0, "q90": 0}
    rng = random.Random(seed); rates = []
    for _ in range(draws):
        sample = rng.choices(metrics, k=len(metrics))
        raw = sum(r["evaluated"] for r in sample)
        rates.append(sum(r["selected"] for r in sample)/raw if raw else 0)
    rates.sort()
    return {"q10": rates[int(.1*(draws-1))], "q50": rates[int(.5*(draws-1))],
            "q90": rates[int(.9*(draws-1))], "draws": draws, "seed": seed,
            "unit": "repository", "denominator": len(metrics)}


def evaluate(manifest_path, baseline, report, ranking, reuse, output):
    manifest_path, baseline, report, ranking, output = map(Path, (manifest_path, baseline, report, ranking, output))
    manifest = read(manifest_path)
    if manifest["schema"] != HANDOFF or manifest["count"] != 50 or manifest["quota"] != 10:
        raise ValueError("readiness requires a frozen pilot of exactly 50 new repositories")
    frozen = manifest["repositories"]; ids = {str(r["repo_id"]) for r in frozen}
    if len(frozen) != 50 or len(ids) != 50:
        raise ValueError("duplicate or missing pilot repository identity")
    if sha(baseline/"unique_issues.jsonl") != manifest["baseline_sha256"] or sha(baseline/"inventory.csv") != manifest["baseline_inventory_sha256"]:
        raise ValueError("baseline changed after pilot freeze")
    if sha(ranking/"repository_ranking.jsonl") != manifest["ranking_sha256"]:
        raise ValueError("ranking changed after pilot freeze")
    summary, old_summary = read(report/"summary.json"), read(baseline/"summary.json")
    protocol_check(manifest["retrieval_protocol"])
    reasons = []
    def gate(condition, reason):
        if not condition: reasons.append(reason)
    gate(summary["retrieval_protocol"] == manifest["retrieval_protocol"] == old_summary["retrieval_protocol"], "retrieval_protocol_changed")
    prior, current = records(baseline/"unique_issues.jsonl"), records(report/"unique_issues.jsonl")
    before = {identity(r): r for r in prior}; after = {identity(r): r for r in current}
    gate(summary["raw_unique"] == len(after)
         and summary["evaluated_unique"] == sum(bool(r["valid"]) for r in after.values())
         and summary["selected_unique_issues"] == sum(bool(r["valid"] and r.get("selection")) for r in after.values()), "summary_counts_do_not_match_canonical_records")
    gate(len(before) == len(prior) and len(after) == len(current), "duplicate_canonical_identities")
    gate(not any(rid in ids for rid, _ in before), "pilot_overlaps_baseline")
    gate(all(i in after and all(after[i].get(k) == r.get(k) for k in ("row", "row_sha256", "valid", "result", "selection", "quarantine")) for i, r in before.items()), "baseline_evaluation_or_selection_changed")
    new = [r for i, r in after.items() if i not in before]
    gate(all(identity(r)[0] in ids for r in new), "new_identity_outside_frozen_pilot")
    gate(summary["status"] == "COMPLETE" and not any(summary[k] for k in ("backlog_pending", "missing_shards", "integrity_errors", "benchmark_overlap")), "pilot_incomplete_or_integrity_error")
    # Duplicate artifact copies are allowed; duplicate canonical identities are checked above.
    with (report/"inventory.csv").open(encoding="utf8", newline="") as stream:
        inventory = {r["repo_id"]: r for r in csv.DictReader(stream)}
    receipts = {}
    for path in reuse:
        for receipt in read(path)["repositories"]:
            rid = str(receipt["repo_id"])
            if rid in receipts and receipts[rid] != receipt:
                raise ValueError("conflicting pilot reuse receipts")
            receipts[rid] = receipt
    gate(ids == set(receipts), "missing_or_unexpected_cache_reuse_receipts")
    metrics = []
    for predicted in frozen:
        rid = str(predicted["repo_id"]); repo_rows = [r for r in new if identity(r)[0] == rid]
        inv = inventory.get(rid, {}); receipt = receipts.get(rid, {})
        raw = len(repo_rows); evaluated = sum(bool(r["valid"]) for r in repo_rows)
        selected = sum(bool(r["valid"] and r.get("selection")) for r in repo_rows)
        informative = sum(bool(r["valid"] and r.get("selection") and int(r["selection"]["index"]["informative_states"]) > 0) for r in repo_rows)
        gate(inv.get("collection_status") == "completed_scope" and int(inv.get("pending", -1)) == 0, "repository_not_complete:"+rid)
        gate(raw <= 10 and evaluated == raw, "quota_or_pending_violation:"+rid)
        gate(receipt.get("schema") == HANDOFF and receipt.get("input_digest") == manifest["input_digest"]
             and receipt.get("cached_rows_retained") and receipt.get("confirmed_from_cache") == predicted["accepted_unique"], "cache_reuse_unverified:"+rid)
        gate(receipt.get("canonical_from_cache", -1)+receipt.get("incremental_raw", -1) == raw, "canonical_cache_accounting_mismatch:"+rid)
        metrics.append({"repo_id": rid, "repo": predicted["repo"], "tier": predicted["tier"],
                        "raw": raw, "evaluated": evaluated, "selected": selected, "informative": informative,
                        "predicted_raw": predicted["expected_raw"], "conservative_raw": predicted["conservative_raw"],
                        "prediction_error": raw-predicted["expected_raw"], "collection_stop_reason": inv.get("collection_stop_reason"),
                        "screening_api_attempts": predicted.get("api_attempts_total", 0), "reuse": receipt})
    total = sum(r["raw"] for r in metrics)
    gate(350 <= total <= 500, "raw_productivity_below_7_per_repository")
    intervals = bootstrap_yield(metrics)
    remaining = [r for r in records(ranking/"repository_ranking.jsonl") if str(r["repo_id"]) not in ids and r["tier"] != "Excluded"]
    # Avoid extrapolating top-ranked yield to untested tiers. Each tier needs >=10 pilot repositories.
    tier_intervals = {}
    for tier in ("A", "B", "C", "D", "Unknown"):
        group = [r for r in metrics if r["tier"] == tier]
        tier_intervals[tier] = bootstrap_yield(group) if len(group) >= 10 else {"q10": 0, "q50": 0, "q90": 0, "denominator": len(group), "insufficient_calibration": True}
    projected = sum(r["conservative_raw"]*tier_intervals.get(r["tier"], {"q10": 0})["q10"] for r in remaining)
    shortfall = max(0, 1000-summary["selected_unique_issues"])
    gate(projected >= shortfall, "conservative_selected_projection_insufficient; stratified_pilot_or_more_evidence_required")
    cpu = sum(r["reuse"].get("evaluation_process_cpu_seconds", 0) for r in metrics)
    timed = sum(r["reuse"].get("timed_evaluations", 0) for r in metrics)
    api_calls = sum(r["screening_api_attempts"]+r["reuse"].get("pilot_http_attempts", 0) for r in metrics)
    pilot_calls = sum(r["reuse"].get("pilot_http_attempts", 0) for r in metrics)
    hits = sum(r["reuse"].get("pilot_cache_hits", 0) for r in metrics)
    gate(timed == sum(r["evaluated"] for r in metrics), "evaluation_cost_measurement_incomplete")
    result = {"schema": "screened-pilot-readiness-v1", "created_at": now(), "decision": "HOLD" if reasons else "PASS",
              "reasons": reasons, "repositories": 50, "raw": total, "mean_raw": total/50,
              "evaluated": sum(r["evaluated"] for r in metrics), "selected": sum(r["selected"] for r in metrics),
              "informative": sum(r["informative"] for r in metrics),
              "zero_yield_repositories": sum(r["raw"] == 0 for r in metrics), "quota_attainment": sum(r["raw"] == 10 for r in metrics)/50,
              "repository_bootstrap": intervals, "tier_bootstrap": tier_intervals,
              "remaining_conservative_selected": projected, "remaining_raw_lower_bound": sum(r["conservative_raw"] for r in remaining),
              "remaining_repositories": len(remaining), "selected_shortfall": shortfall,
              "evaluation_process_cpu_seconds": cpu, "cpu_seconds_per_evaluated": cpu/timed if timed else None,
              "accepted_from_cache": sum(r["reuse"].get("canonical_from_cache", 0) for r in metrics),
              "accepted_incremental": sum(r["reuse"].get("incremental_raw", 0) for r in metrics),
              "api_attempts_screening_and_pilot": api_calls, "api_attempts_per_accepted": api_calls/total if total else None,
              "pilot_api_attempts": pilot_calls, "pilot_cache_hits": hits,
              "pilot_cache_hit_rate": hits/(pilot_calls+hits) if pilot_calls+hits else None,
              "artifact_bytes": sum(r["reuse"].get("artifact_bytes", 0) for r in metrics),
              "evaluated_case_distribution": dict(Counter(r.get("result", {}).get("case") for r in new if r["valid"])),
              "global_canonical_hop_distribution": summary.get("canonical_hop_distribution"),
              "input_digest": manifest["input_digest"], "baseline_run": manifest["baseline_run"],
              "pilot_manifest_sha256": sha(manifest_path), "pilot_report_sha256": sha(report/"unique_issues.jsonl"),
              "pilot_inventory_sha256": sha(report/"inventory.csv"), "ranking_sha256": sha(ranking/"repository_ranking.jsonl"),
              "selection_bias": "Top 50 are selected by screening; confirmed cache yield is not independent prediction validation.",
              "review_decision": "Scale only after PASS; retain every zero-yield repository in the denominator."}
    output.mkdir(parents=True, exist_ok=True)
    write(output/"scale_readiness.json", result)
    write(output/"pilot_repository_metrics.json", metrics)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reuse-root"); p.add_argument("--manifest"); p.add_argument("--baseline")
    p.add_argument("--report"); p.add_argument("--ranking"); p.add_argument("--reuse", nargs="*")
    p.add_argument("--output", required=True)
    a = p.parse_args()
    if a.reuse_root:
        print(json.dumps({"repositories": len(reuse_receipt(a.reuse_root, a.output))}))
    else:
        if not all((a.manifest, a.baseline, a.report, a.ranking, a.reuse)):
            p.error("readiness requires manifest, baseline, report, ranking and reuse receipts")
        print(json.dumps(evaluate(a.manifest, a.baseline, a.report, a.ranking, a.reuse, a.output), indent=2))
