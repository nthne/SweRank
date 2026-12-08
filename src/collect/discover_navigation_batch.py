"""Discover and freeze real expansion candidates with audited disjoint search partitions."""
import argparse
import csv
import hashlib
import json
import os
import shutil
import time
from datetime import date, timedelta, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from navigation_exclusions import Exclusions, require_resolved
from navigation_resume import read, write, candidates
from sample_sweloc import api


def partitions(part):
    lo, hi, first, last, small, large = part
    if lo < hi:
        mid = (lo + hi) // 2
        return [(mid + 1, hi, first, last, small, large), (lo, mid, first, last, small, large)]
    if first < last:
        mid = first + (last - first) // 2
        return [(lo, hi, first, mid, small, large), (lo, hi, mid + timedelta(days=1), last, small, large)]
    if small < large:
        mid = (small + large) // 2
        return [(lo, hi, first, last, small, mid), (lo, hi, first, last, mid + 1, large)]
    raise ValueError("search partition still exceeds 1000; cannot safely enumerate")


def discover(exclusions, inventory, output, count=1000, reserve=400, frozen=None, request=api, pace=2.2,
             assigned=None):
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise ValueError("discovery output must be empty; never overwrite a frozen batch")
    if count < 1 or reserve < 0:
        raise ValueError("invalid candidate counts")
    manifest = read(exclusions)
    excluded = Exclusions([manifest])
    # Expansion must resolve benchmark rename aliases to IDs before admitting new repos.
    require_resolved(manifest)
    prior_ids, prior_names, resume = set(), set(candidates(frozen) if frozen else []), []
    if assigned:
        for row in read(assigned):
            prior_ids.add(str(row["repo_id"]))
            prior_names.update(n.lower() for n in [row["repo"], *row.get("aliases", [])])
    with Path(inventory).open(encoding="utf8", newline="") as stream:
        for row in csv.DictReader(stream):
            if int(row.get("pending") or 0):
                raise ValueError("resolve evaluation backlog before discovering expansion candidates")
            if row.get("collection_status") == "unstarted" and not frozen:
                continue  # Explicit policy: unassigned, unstarted frozen candidates may enter expansion.
            if row.get("repo_id"):prior_ids.add(str(row["repo_id"]))
            prior_names.add(row["repo"].lower())
            if row.get("collection_status") == "partial":resume.append(row["repo"])
    token = os.getenv("GITHUB_TOKEN", "")
    output.mkdir(parents=True, exist_ok=True)
    audit, accepted, rejected = [], {}, []
    today = datetime.now(timezone.utc).date()
    queue = [(100, 1000000000, date(2007, 1, 1), today, 0, 150000)]
    status, failure = "COMPLETE", None
    try:
        while queue and len(accepted) < count + reserve:
            part = queue.pop(0)
            lo, hi, first, last, small, large = part
            query = (f"language:Python is:public fork:false archived:false stars:{lo}..{hi} "
                     f"created:{first.isoformat()}..{last.isoformat()} size:{small}..{large}")
            for page in range(1, 11):
                result = request("/search/repositories?" + urlencode({"q": query, "sort": "stars", "order": "desc", "per_page": 100, "page": page}), token)
                audit.append({"query": query, "page": page, "at": datetime.now(timezone.utc).isoformat(),
                              "total_count": result["total_count"], "returned": len(result["items"]),
                              "incomplete_results": result.get("incomplete_results", False)})
                write(output / "discovery_audit.json", audit)
                if result.get("incomplete_results"):
                    raise ValueError("GitHub returned incomplete search results")
                if result["total_count"] > 1000:
                    queue[0:0] = partitions(part)
                    break
                for repo in result["items"]:
                    rid, name = str(repo["id"]), repo["full_name"].lower()
                    reason = None
                    if excluded.matches(rid, name):reason = "benchmark_overlap"
                    elif rid in prior_ids or name in prior_names:reason = "previously_assigned_or_inspected"
                    elif (repo.get("private") or repo.get("fork") or repo.get("archived") or repo.get("disabled")
                          or not repo.get("has_issues") or repo.get("language") != "Python"
                          or repo.get("stargazers_count", 0) < 100 or repo.get("size", 150001) > 150000):reason = "quality_gate"
                    if reason:
                        rejected.append({"id": rid, "repo": name, "reason": reason})
                        continue
                    accepted.setdefault(rid, {"repo_id": repo["id"], "repo": name, "url": repo["html_url"],
                                              "stars": repo["stargazers_count"], "size": repo["size"], "language": repo["language"],
                                              "open_issues_count": repo.get("open_issues_count", 0), "topics": repo.get("topics", []),
                                              "partition": query, "discovered_at": audit[-1]["at"]})
                    if len(accepted) >= count + reserve:break
                if len(result["items"]) < 100 or page * 100 >= result["total_count"] or len(accepted) >= count + reserve:break
                time.sleep(pace)
            time.sleep(pace)
    except Exception as exc:
        status, failure = "PARTIAL", str(exc)
    rows = list(accepted.values())
    write(output / "candidate_metadata.json", rows)
    shutil.copy2(exclusions, output / "exclusions.json")
    primary, spare = rows[:count], rows[count:count + reserve]
    stem = f"candidate_repositories_{count}"
    files = {stem + ".txt": [r["repo"] for r in primary], stem + "_urls.txt": [r["url"] for r in primary],
             "reserve_repositories.txt": [r["repo"] for r in spare], "resume_repositories.txt": sorted(set(resume))}
    hashes = {}
    for name, lines in files.items():
        payload = "".join(line + "\n" for line in lines).encode()
        (output / name).write_bytes(payload)
        hashes[name] = hashlib.sha256(payload).hexdigest()
    (output / "candidate_metadata.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
    with (output / "candidate_metadata.csv").open("w", encoding="utf8", newline="") as stream:
        fields = ["repo_id", "repo", "url", "stars", "size", "language", "open_issues_count", "topics", "partition", "discovered_at"]
        w = csv.DictWriter(stream, fieldnames=fields); w.writeheader(); w.writerows(rows)
    metadata = {"status": status if len(primary) == count else "PARTIAL", "requested": count, "candidate_count": len(primary),
                "reserve_count": len(spare), "error": failure, "sha256": hashes, "queries": audit, "rejected": rejected,
                "exclusions_sha256": hashlib.sha256(Path(exclusions).read_bytes()).hexdigest(),
                "inventory_sha256": hashlib.sha256(Path(inventory).read_bytes()).hexdigest(),
                "unstarted_policy": "exclude_all_frozen_assignments_when_frozen_list_supplied; otherwise_allow_unstarted",
                "sampling": "descending_star_partitions; training_sampling_not_unbiased_benchmark"}
    if assigned:
        metadata["assigned_repositories_sha256"] = hashlib.sha256(Path(assigned).read_bytes()).hexdigest()
    write(output / "discovery_metadata.json", metadata)
    return metadata


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("exclusions", "inventory", "output"):p.add_argument("--" + name, required=True)
    p.add_argument("--count", type=int, default=1000); p.add_argument("--reserve", type=int, default=400)
    p.add_argument("--frozen-candidates")
    p.add_argument("--assigned-repositories")
    a = p.parse_args()
    result = discover(a.exclusions, a.inventory, a.output, a.count, a.reserve, a.frozen_candidates,
                      assigned=a.assigned_repositories)
    print(json.dumps({k:v for k,v in result.items() if k not in ("queries", "rejected")}, indent=2))
    return 0 if result["status"] == "COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
