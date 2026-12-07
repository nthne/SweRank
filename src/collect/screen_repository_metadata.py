"""Resolve frozen repository IDs and classify metadata without inferring yield from stars."""
from sample_sweloc import RateLimitDeferred
from screening_common import now
from navigation_resume import write


def screen_metadata(candidate, client, exclusions, prior_ids, prior_names):
    rid, name = str(candidate["repo_id"]), candidate["repo"]
    row = {"repo_id": rid, "repo": name, "url": candidate["url"], "pool": candidate["pool"],
           "closed_issue_count": None, "merged_pr_count": None,
           "observed_linked_prs": None, "provenance": {"frozen_candidate": candidate, "screened_at": now()}}
    if exclusions.matches(rid, name):
        return {**row, "status": "REJECTED", "stop_reason": "benchmark_overlap"}
    if rid in prior_ids or name in prior_names:
        return {**row, "status": "ALREADY_PROCESSED", "stop_reason": "baseline_inventory"}
    try:
        meta = client.request("/repositories/" + rid)
    except RateLimitDeferred:
        raise
    except RuntimeError as exc:
        if "GitHub API 404:" in str(exc) or "GitHub API 410:" in str(exc):
            return {**row, "status": "REJECTED", "stop_reason": "repository_deleted_or_unavailable"}
        raise
    if str(meta["id"]) != rid:
        raise ValueError("repository stable ID mismatch")
    name = meta["full_name"].lower()
    reason = "benchmark_overlap" if exclusions.matches(rid, name) else (
        "pull_requests_disabled" if meta.get("has_pull_requests") is False else (
        "repository_quality_gate" if any(meta.get(k) for k in ("private", "fork", "archived", "disabled"))
        or meta.get("language") != "Python" or not meta.get("has_issues")
        or meta.get("stargazers_count", 0) < 100 or meta.get("size", 150001) > 150000 else None))
    write(client.root / "repository.json", meta)
    return {**row, "repo": name, "url": meta["html_url"], "language": meta.get("language"),
            "stars": meta.get("stargazers_count"), "size_kb": meta.get("size"),
            "created_at": meta.get("created_at"), "pushed_at": meta.get("pushed_at"),
            "has_issues": meta.get("has_issues"), "has_pull_requests": meta.get("has_pull_requests"),
            "status": "REJECTED" if reason else "METADATA_READY",
            "stop_reason": reason, "aliases": sorted({candidate["repo"], name})}
