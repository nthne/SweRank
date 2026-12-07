"""Frozen PR observation and exact validation through the existing collector."""
from pathlib import Path
from types import SimpleNamespace
from collections import Counter
from master_navigation_v2 import repo_collect, fixing_issues
from navigation_resume import read, write, selected_rows
from screening_common import now, key, jsonl, recover_audit


def observe_prs(metadata, client, max_pages=1):
    if not 1 <= max_pages <= 20:
        raise ValueError("PR page budget must be 1..20")
    name = metadata["repo"]
    path = f"/repos/{name}/pulls?state=closed&sort=updated&direction=desc"
    observed = list(client.pages(path, client.token, max_pages, client.root / "pr_pages"))
    unique, drift = {}, []
    for pr in observed:
        if pr["number"] in unique:
            first = unique[pr["number"]]
            if (any(first[side]["sha"] != pr[side]["sha"] for side in ("base", "head"))
                    or fixing_issues(first, name) != fixing_issues(pr, name)):
                raise ValueError("inconsistent PR snapshots across frozen pages")
            drift.append({"pr_number": pr["number"], "action": "keep_first_frozen_record",
                          "first_sha256": key(first), "duplicate_sha256": key(pr)})
        else:
            unique[pr["number"]] = pr
    records = list(unique.values())
    if drift:
        write(client.root / "pr_page_drift.json", drift)
    linked = [p for p in records if p.get("merged_at") and fixing_issues(p, name)]
    # An observed earlier merged candidate is validated before a later duplicate.
    linked.sort(key=lambda p: (p["merged_at"], p["number"]))
    last_page = min(max_pages, len(observed) // 100 + 1)
    # A page exactly 100 long is not evidence of end of history.
    ended = len(observed) < 100 * max_pages
    scope = {"ordering": "updated_desc_frozen_pages; validation_merged_at_ascending",
             "max_pages": max_pages, "observed_prs": len(records),
             "merged_prs": sum(bool(p.get("merged_at")) for p in records), "linked_prs": len(linked),
             "history_end_observed": ended, "history_snapshot_complete": ended and not drift,
             "pagination_drift": bool(drift), "page_budget_reached": not ended,
             "observed_at": now(), "last_observed_page": last_page,
             "page_snapshot_digest": key(records)}
    write(client.root / "pr_scope.json", scope)
    return linked, scope


def validate_prs(metadata, client, exclusions, linked, scope, linked_budget=30, quota=10):
    if not 0 <= linked_budget <= 200 or quota != 10:
        raise ValueError("screening requires quota 10 and linked budget 0..200")
    progress, audits = recover_audit(client.root)
    before = {p["pr_number"] for p in audits}
    if linked_budget:
        client.frozen_prs = {f"/repos/{metadata['repo']}/pulls/{p['number']}": p for p in linked}
        args = SimpleNamespace(max_prs=linked_budget, max_issues_per_repo=quota,
                               pr_pages=scope["max_pages"], min_stars=100, max_size_kb=150000)
        rows, report = repo_collect(metadata["repo"], args, exclusions, client.root,
                                   request=client.request, page_reader=client.pages, source_reader=client.source,
                                   pr_records=linked, metadata=read(client.root / "repository.json"), token=client.token)
        # The shared collector does not write a completion marker; this is a bounded checkpoint.
        progress, audits = recover_audit(client.root)
    canonical = list(selected_rows(progress.get("rows", [])))
    jsonl(client.root / "accepted_issues.jsonl", canonical)
    done = set(progress.get("processed_prs", []))
    remaining = sum(p["number"] not in done for p in linked)
    seen, successful, accepted_prs = set(), 0, 0
    for audit in sorted(audits, key=lambda p: ((p.get("pr") or {}).get("merged_at") or "~", p["pr_number"])):
        rows = audit.get("rows", [])
        fresh = {(str(r["repo_id"]), r["issue_number"]) for r in rows} - seen
        if rows:
            accepted_prs += 1
        if fresh:
            successful += 1; seen.update(fresh)
    count = len(canonical)
    if count > quota:
        raise ValueError("screening unique issue quota exceeded")
    exhausted = (scope["history_snapshot_complete"] and not remaining) or len(done) >= 200
    status = ("QUOTA_CONFIRMED" if count == quota else "EXHAUSTED_ZERO" if exhausted and not count
              else "LOW_YIELD" if exhausted or len(done) >= 5 else "INSUFFICIENT_EVIDENCE")
    return {**metadata, "status": status, "observed_prs": scope["observed_prs"],
            "observed_merged_prs": scope["merged_prs"], "observed_linked_prs": len(linked),
            "linked_prs_checked": len(done), "successful_prs": successful,
            "accepted_prs": accepted_prs, "accepted_unique": count,
            "linked_remaining": remaining,
            **{k: min(remaining, max(0, 200-len(done))) for k in ("M_low", "M_mid", "M_high")},
            "scope_exhausted": exhausted, "history_end_observed": scope["history_end_observed"],
            "quota_reached": count == quota, "scope": scope,
            "stop_reason": "quota_reached" if count == quota else "history_end" if exhausted
                           else "linked_budget" if remaining else "frozen_page_budget",
            "rejections": progress.get("rejections", {}), "new_processed_prs": len(done - before),
            "novelty_rate": successful / accepted_prs if accepted_prs else None}
