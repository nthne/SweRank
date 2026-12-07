"""Progressively screen frozen repositories without cloning, graphing or embedding."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys

from navigation_resume import read, write, selected_rows
from sample_sweloc import RateLimitDeferred
from screening_common import SCHEMA, inputs, key, now, jsonl, RequestBudget, ScreeningClient, recover_audit
from screen_repository_metadata import screen_metadata
from screen_repository_prs import observe_prs, validate_prs


def screen(input_dir, baseline, baseline_run, output, stage="light", session="screening-001",
           exclusions=None, shard_index=0, shard_count=20, max_requests=900, max_seconds=4200,
           max_pages=1, linked_budget=30, quota=10, only=None, expected_count=1400, request=None):
    output = Path(output)
    if not 0 <= shard_index < shard_count or quota != 10 or stage not in ("metadata", "light", "exact"):
        raise ValueError("invalid screening scope or quota")
    candidates, excluded, prior_ids, prior_names, provenance, baseline_summary = inputs(
        input_dir, baseline, baseline_run, exclusions, expected_count)
    if baseline_summary["goal_reached"]:
        raise ValueError("selected goal already reached")
    contract = {**provenance, "session": session, "quota": quota, "shard_count": shard_count}
    contract_path = output / "input_provenance.json"
    if contract_path.exists() and read(contract_path) != contract:
        raise ValueError("screening session/input/schema mismatch")
    write(contract_path, contract)
    config = dict(stage=stage, shard_index=shard_index, shard_count=shard_count,
                  max_requests=max_requests, max_seconds=max_seconds, max_pages=max_pages,
                  linked_budget=linked_budget, quota=quota, started_at=now())
    write(output / "screening_config.json", config)
    attempt = {"run_id": os.getenv("GITHUB_RUN_ID"), "head_sha": os.getenv("GITHUB_SHA"),
               "started_at": now(), "status": "RUNNING", "stage": stage}
    write(output / "screening_attempt.json", attempt)
    budget = RequestBudget(max_requests, max_seconds, output / "request_budget.json")
    ids = set(Path(only).read_text().splitlines()) if only else None
    if ids is not None and not ids <= {str(r["repo_id"]) for r in candidates}:
        raise ValueError("requested repository outside frozen input")
    assigned = sorted(candidates, key=lambda r: int(r["repo_id"]))[shard_index::shard_count]
    def priority(row):
        path = output / "repos" / str(row["repo_id"]) / "screening_result.json"
        old = read(path) if path.exists() else {}
        return (-(old.get("accepted_unique") or 0), -(old.get("observed_linked_prs") or 0),
                row.get("size", 0), int(row["repo_id"]))
    assigned.sort(key=priority)
    results = []
    deferred = False
    for candidate in assigned:
        rid = str(candidate["repo_id"]); root = output / "repos" / rid
        saved = root / "screening_result.json"
        if ids is not None and rid not in ids and saved.exists():
            results.append(read(saved)); continue
        client = ScreeningClient(root, budget, request=request)
        result = {"repo_id": rid, "repo": candidate["repo"], "url": candidate["url"],
                  "pool": candidate["pool"], "accepted_unique": 0, "linked_prs_checked": 0,
                  "successful_prs": 0, "M_low": None, "M_mid": None, "M_high": None}
        start_calls = budget.calls
        try:
            prior = read(saved) if saved.exists() else {}
            if stage == "exact" and prior.get("quota_reached") and prior.get("accepted_unique") == 10:
                # A confirmed quota needs no additional history even when other repositories deepen.
                progress, _ = recover_audit(root)
                canonical = list(selected_rows(progress.get("rows", [])))
                if len(canonical) != 10 or str(read(root/"repository.json")["id"]) != rid:
                    raise ValueError("quota checkpoint identity/count mismatch")
                jsonl(root/"accepted_issues.jsonl", canonical)
                result = prior
            elif deferred or (ids is not None and rid not in ids):
                if saved.exists():
                    result = read(saved)
                else:
                    result.update(status="PARTIAL", stop_reason="not_yet_screened_in_this_scope")
            else:
                budget.check_time()
                metadata = screen_metadata(candidate, client, excluded, prior_ids, prior_names)
                result.update(metadata)
                if metadata["status"] == "METADATA_READY" and stage != "metadata":
                    linked, scope = observe_prs(metadata, client, max_pages)
                    result.update(validate_prs(metadata, client, excluded, linked, scope,
                                              linked_budget if stage == "exact" else 0, quota))
        except RateLimitDeferred as exc:
            progress, _ = recover_audit(root)
            result.update(status="PARTIAL", stop_reason=str(exc), retryable=True,
                          accepted_unique=len(list(selected_rows(progress.get("rows", [])))),
                          linked_prs_checked=progress.get("prs_inspected", 0))
            deferred = True
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
            result.update(status="FAILED", stop_reason=str(exc), retryable=True)
        if result["status"] in ("PARTIAL", "FAILED"):
            # A PR may commit rows before the next PR exhausts the shared budget.
            # The canonical view must reflect durable progress even when validation cannot return.
            progress, _ = recover_audit(root)
            canonical = list(selected_rows(progress.get("rows", [])))
            jsonl(root/"accepted_issues.jsonl", canonical)
            result.update(accepted_unique=len(canonical), linked_prs_checked=progress.get("prs_inspected", 0))
        result.update(schema=SCHEMA, session=session, input_digest=key(contract),
                      cache_path=str(root.relative_to(output)), updated_at=now(),
                      cache_shard=shard_index, cache_artifact=f"screening-cache-{shard_index}",
                      cache_artifact_run_id=os.getenv("GITHUB_RUN_ID"),
                      api_attempts_this_run=budget.calls-start_calls)
        if saved.exists():
            result["api_attempts_total"] = read(saved).get("api_attempts_total", 0) + budget.calls-start_calls
        else:
            result["api_attempts_total"] = budget.calls-start_calls
        write(saved, result); results.append(result)
        jsonl(output / "screening_results.jsonl", results)
        print(json.dumps({k: result.get(k) for k in ("repo_id", "repo", "status", "accepted_unique",
                                                    "linked_prs_checked", "stop_reason")}), flush=True)
    summary = {"schema": SCHEMA, "session": session, "shard_index": shard_index,
               "assigned": len(assigned), "repositories": len(results), "stage": stage,
               "status_counts": dict(Counter(r["status"] for r in results)),
               "accepted_unique": sum(r.get("accepted_unique", 0) for r in results),
               "http_attempts": budget.calls, "cache_hits": budget.hits,
               "status": "PARTIAL" if any(r["status"] in ("PARTIAL", "FAILED") for r in results) else "COMPLETE",
               "input_digest": key(contract), "updated_at": now()}
    write(output / "screening_summary.json", summary)
    write(output / "screening_attempt.json", {**attempt, "status": summary["status"], "completed_at": now()})
    return summary


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", required=True); p.add_argument("--baseline-run", required=True)
    p.add_argument("--baseline-report"); p.add_argument("--output", required=True)
    p.add_argument("--session", default="screening-001"); p.add_argument("--exclusions")
    p.add_argument("--stage", choices=("metadata", "light", "exact"), default="light")
    for name, default in (("shard-index", 0), ("shard-count", 20), ("max-requests", 900),
                          ("max-seconds", 4200), ("max-pages", 1), ("linked-budget", 30),
                          ("quota", 10), ("expected-count", 1400)):
        p.add_argument("--"+name, type=int, default=default)
    p.add_argument("--only", help="Frozen text list of repository IDs selected for deeper screening")
    a = p.parse_args(argv)
    baseline = Path(a.baseline_report) if a.baseline_report else Path(a.output)/"baseline"
    if not baseline.exists():
        local = Path("outputs/navigation-ops") / ("main-pilot-report-"+str(a.baseline_run))
        if local.exists():
            baseline = local
        else:
            p.error("download baseline master-quality-report and provide --baseline-report")
    summary = screen(a.input, baseline, a.baseline_run, a.output, a.stage, a.session, a.exclusions,
                     a.shard_index, a.shard_count, a.max_requests, a.max_seconds, a.max_pages,
                     a.linked_budget, a.quota, a.only, a.expected_count)
    print(json.dumps(summary, indent=2))
    return int(summary["status"] != "COMPLETE")


if __name__ == "__main__":
    raise SystemExit(main())
