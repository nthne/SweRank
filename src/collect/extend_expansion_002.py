"""Discovery-only isolated expansion. Never changes the previous baseline."""
import csv
import json
from pathlib import Path
from discover_navigation_batch import discover
from navigation_exclusions import Exclusions, require_resolved

def main():
    root = Path("manifests/navigation-expansion-002")
    m = json.loads((root / "exclusion_snapshot.json").read_text())
    if m["status"] != "USER_CONFIRMED_LOCAL_SCOPE":
        raise ValueError("Unconfirmed local inventory")
    report = json.loads(Path("baseline/summary.json").read_text())
    if report["status"] != "COMPLETE" or report["backlog_pending"] or report["missing_shards"] or report["integrity_errors"] or report["selected_unique_issues"] >= 1000:
        raise ValueError("Invalid complete baseline")
    names, ids = set(m["repo_names"]), set(m["repo_ids"])
    seed = Path("seed")
    seed_rows = json.loads((seed/"candidate_metadata.json").read_text())
    audit0 = json.loads((seed/"validation.json").read_text())
    if audit0["status"] != "COMPLETE" or len(seed_rows) != 1000:
        raise ValueError("Invalid seed discovery")
    seed_names = {r["repo"].lower() for r in seed_rows}
    seed_ids = {str(r["repo_id"]) for r in seed_rows}
    if len(seed_names) != 1000 or len(seed_ids) != 1000:
        raise ValueError("Duplicate seed identities")
    current = Path("current-input")
    assigned = current / "assigned_repositories.json"
    if not assigned.is_file():
        raise ValueError("Current assignment artifact missing")
    rows = json.loads(assigned.read_text())
    for row in rows:
        ids.add(str(row["repo_id"]))
        names.update(n.lower() for n in [row["repo"], *row.get("aliases", [])])
    names.update(x.strip().lower() for x in (current/"candidates.txt").read_text().splitlines() if x.strip())
    with open("baseline/inventory.csv", newline="", encoding="utf8") as f:
        for row in csv.DictReader(f):
            names.add(row["repo"].lower())
            if row.get("repo_id"):
                ids.add(str(row["repo_id"]))
    if seed_names & names or seed_ids & ids:
        raise ValueError("Seed overlaps current baseline or assignments")
    names.update(seed_names)
    ids.update(seed_ids)
    # Separate name-only and ID-only entries to avoid inventing associations.
    # discover() accepts arbitrary alias lists; use a real ID for the names row.
    if not ids:
        raise ValueError("Missing repository IDs")
    anchor = min(names)
    assignments = [{"repo_id": rid, "repo": anchor} for rid in sorted(ids)]
    assignments[0]["aliases"] = sorted(names)
    Path("global-assigned.json").write_text(json.dumps(assignments))
    exclusions = current / "exclusions.json"
    benchmark = json.loads(exclusions.read_text())
    require_resolved(benchmark)
    excluded = Exclusions([benchmark])
    result = discover(exclusions, "baseline/inventory.csv", "discovery", count=400, reserve=0,
                      frozen=current/"candidates.txt", assigned="global-assigned.json")
    out = Path("discovery")
    found = json.loads((out/"candidate_metadata.json").read_text())
    found_names = {r["repo"].lower() for r in found}
    found_ids = {str(r["repo_id"]) for r in found}
    audit = {"status": result["status"], "requested": 400, "candidate_count": len(found),
             "unique_names": len(found_names), "unique_ids": len(found_ids),
             "existing_name_overlap": len(found_names & names), "existing_id_overlap": len(found_ids & ids),
             "benchmark_overlap": sum(excluded.matches(r["repo_id"], r["repo"]) for r in found),
             "prior_names": len(names), "prior_ids": len(ids), "baseline_run": 48825601320,
             "assignment_run": 48825074372}
    valid = (result["status"] == "COMPLETE" and len(found) == len(found_names) == len(found_ids) == 400
             and not any(audit[k] for k in ("existing_name_overlap","existing_id_overlap","benchmark_overlap")))
    audit["status"] = "COMPLETE" if valid else "PARTIAL"
    (out/"validation.json").write_text(json.dumps(audit, indent=2))
    print(json.dumps(audit, indent=2))
    if not valid:
        raise ValueError("Discovery validation failed")
    import hashlib, shutil
    from navigation_resume import write
    combined = Path("combined")
    combined.mkdir()
    rows = seed_rows + found
    if any(excluded.matches(r["repo_id"], r["repo"]) for r in rows):
        raise ValueError("Combined benchmark overlap")
    write(combined/"candidate_metadata.json", rows)
    shutil.copy2(exclusions, combined/"exclusions.json")
    files = {"candidate_repositories_1000.txt": [r["repo"] for r in seed_rows], "candidate_repositories_1000_urls.txt": [r["url"] for r in seed_rows], "reserve_repositories.txt": [r["repo"] for r in found]}
    hashes = {}
    for name, lines in files.items():
        payload = "".join(line+"\n" for line in lines).encode()
        (combined/name).write_bytes(payload)
        hashes[name] = hashlib.sha256(payload).hexdigest()
    write(combined/"discovery_metadata.json", {"status":"COMPLETE","requested":1000,"candidate_count":1000,"reserve_count":400,"sha256":hashes})
    write(combined/"validation.json", {"status":"COMPLETE","candidate_count":1400,"unique_names":len({r["repo"] for r in rows}),"unique_ids":len({str(r["repo_id"]) for r in rows}),"seed_run":48934938777,"baseline_run":48825601320})
if __name__ == "__main__":
    main()
