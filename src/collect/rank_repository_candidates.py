"""Deterministically rank verified screening results with dimensionless cost proxies."""
import argparse
import csv
import json
from pathlib import Path
import statistics
from screening_common import SCHEMA, key, now, jsonl, sha
from navigation_resume import read, write
from estimate_repository_yield import estimate

VERSION = "confirmed-conservative-cost-v1"
WEIGHTS = {"api": .5, "clone": .2, "graph": .3}


def rank(rows, selected_yield=202/1640):
    values = []
    for original in rows:
        row = {**original, **estimate(original, selected_yield)}
        a = row.get("accepted_unique", 0)
        excluded = row["status"] in ("REJECTED", "ALREADY_PROCESSED")
        unknown = row["status"] in ("PARTIAL", "FAILED", "METADATA_READY") or row["insufficient_evidence"]
        tier = ("Excluded" if excluded else "Unknown" if unknown and a < 7 else
                "A" if a == 10 else "B" if a >= 7 else
                "C" if not unknown and row["conservative_raw"] >= 7 else "Unknown" if unknown else "D")
        if row["status"] in ("PARTIAL", "FAILED"):
            tier = "Unknown"
        size = max(0, row.get("size_kb") or row.get("provenance", {}).get("frozen_candidate", {}).get("size", 0))
        remaining = max(0, 10-a)
        components = {"api": 0 if not remaining else 4*(row.get("M_mid") or remaining),
                      "clone": size, "graph": math_sqrt(size)*max(1, row["expected_raw"])}
        values.append({**row, "tier": tier, "cost_components": components})
    normalizers = {name: statistics.median([r["cost_components"][name] for r in values if r["cost_components"][name] > 0]) or 1
                   if any(r["cost_components"][name] > 0 for r in values) else 1 for name in WEIGHTS}
    for row in values:
        cost = sum(WEIGHTS[name]*row["cost_components"][name]/normalizers[name] for name in WEIGHTS)
        row.update(normalized_remaining_cost=cost, estimated_cost=cost,
                   score=row["conservative_raw"]/(1+cost), ranking_version=VERSION,
                   cost_weights=WEIGHTS, cost_normalizers=normalizers,
                   pilot_eligible=row["tier"] in ("A", "B", "C"))
    order = {tier: index for index, tier in enumerate(("A", "B", "C", "D", "Unknown", "Excluded"))}
    return sorted(values, key=lambda r: (order[r["tier"]], -r.get("accepted_unique", 0), -r["score"], int(r["repo_id"])))


def math_sqrt(value):
    return value ** .5


def export(screening, output, expected_count=1400, selected_yield=202/1640):
    screening, output = Path(screening), Path(output)
    files = sorted(screening.rglob("screening_result.json"))
    rows = [read(path) for path in files]
    if len({str(r["repo_id"]) for r in rows}) != len(rows):
        raise ValueError("duplicate repository screening result")
    contracts = {r["input_digest"] for r in rows}
    if len(contracts) != 1:
        raise ValueError("mixed screening inputs/sessions")
    ranked = rank(rows, selected_yield)
    unfinished = any(read(p).get("status") == "RUNNING" for p in screening.rglob("screening_attempt.json"))
    output.mkdir(parents=True, exist_ok=True)
    jsonl(output/"screening_results.jsonl", rows)
    jsonl(output/"repository_ranking.jsonl", ranked)
    fields = ["repo_id", "repo", "url", "status", "tier", "observed_prs", "linked_prs_checked",
              "successful_prs", "accepted_unique", "M_low", "M_mid", "M_high", "expected_raw",
              "conservative_raw", "expected_selected", "estimated_cost", "score", "quota_reached",
              "stop_reason", "cache_path", "input_digest", "ranking_version", "pilot_eligible",
              "confirmed_lower_bound", "raw_q90", "insufficient_evidence", "sensitivity",
              "cost_components", "cost_weights", "cost_normalizers", "normalized_remaining_cost"]
    def csv_file(name, items, columns=fields):
        with (output/name).open("w", encoding="utf8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows({k: json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v for k, v in row.items()}
                            for row in items)
    csv_file("repository_ranking.csv", ranked)
    csv_file("repository_metadata.csv", ranked, ["repo_id", "repo", "url", "pool", "language", "stars",
             "size_kb", "created_at", "pushed_at", "has_issues", "has_pull_requests", "closed_issue_count", "merged_pr_count",
             "observed_prs", "observed_merged_prs", "observed_linked_prs", "status", "provenance"])
    csv_file("insufficient_evidence.csv", [r for r in ranked if r["tier"] == "Unknown"])
    csv_file("rejected_repositories.csv", [r for r in ranked if r["tier"] == "Excluded"])
    (output/"eligible_repositories.txt").write_text("".join(r["repo"]+"\n" for r in ranked if r["pilot_eligible"]), encoding="utf8")
    from collections import Counter
    summary = {"schema": SCHEMA, "ranking_version": VERSION, "created_at": now(),
               "repositories": len(ranked), "expected_repositories": expected_count,
               "status": "COMPLETE" if len(ranked) == expected_count and not unfinished and not any(r["status"] in ("PARTIAL", "FAILED") for r in ranked) else "PARTIAL",
               "status_counts": dict(Counter(r["status"] for r in ranked)),
               "tier_counts": dict(Counter(r["tier"] for r in ranked)),
               "confirmed_raw": sum(r.get("accepted_unique", 0) for r in ranked if r["tier"] != "Excluded"),
               "pilot_eligible_repositories": sum(r["pilot_eligible"] for r in ranked),
               "input_digest": next(iter(contracts)), "cost_weights": WEIGHTS,
               "top50_conservative_raw": sum(r["conservative_raw"] for r in [v for v in ranked if v["pilot_eligible"]][:50])}
    write(output/"screening_summary.json", summary)
    write(output/"checksums.json", {p.name: sha(p) for p in sorted(output.iterdir()) if p.is_file() and p.name != "checksums.json"})
    return summary


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--screening", required=True); p.add_argument("--output", required=True)
    p.add_argument("--expected-count", type=int, default=1400)
    p.add_argument("--baseline-selected", type=int, default=202); p.add_argument("--baseline-evaluated", type=int, default=1640)
    a = p.parse_args(argv)
    result = export(a.screening, a.output, a.expected_count, a.baseline_selected/a.baseline_evaluated)
    print(json.dumps(result, indent=2)); return 0


if __name__ == "__main__":
    raise SystemExit(main())
