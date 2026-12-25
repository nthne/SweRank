"""Reconcile locally recoverable provenance blockers in final_data (dry-run by default)."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def reconcile(root, apply=False):
    root = Path(root).resolve()
    catalog = read_json(root / "audit/catalog.json")
    repos = read_json(root / "raw/repositories.json")
    repo_map = {str(r["id"]): r for r in repos}
    snapshots = {
        (r["repo_id"], r["base_commit"]): r["snapshot_ref"]
        for r in catalog
        if r.get("snapshot_status") == "checksum_verified" and r.get("snapshot_ref")
    }

    fixed_repo = 0
    fixed_snap = 0
    newly_fork = []
    before_blockers = Counter(b for r in catalog for b in r["blockers"])
    before_strict = sum(bool(r["strict_eligible"]) for r in catalog)

    for row in catalog:
        changed = False
        if "repository_metadata_missing" in row["blockers"] and str(row["repo_id"]) in repo_map:
            meta = repo_map[str(row["repo_id"])]
            row["blockers"] = [b for b in row["blockers"] if b != "repository_metadata_missing"]
            parent_id = meta.get("parent", {}).get("id") if isinstance(meta.get("parent"), dict) else None
            row["parent_repo_id"] = str(parent_id) if parent_id else row.get("parent_repo_id")
            if meta.get("fork"):
                if "fork_repository" not in row["blockers"]:
                    row["blockers"].append("fork_repository")
                newly_fork.append(row["issue_id"])
            fixed_repo += 1
            changed = True

        key = (row["repo_id"], row["base_commit"])
        if "base_snapshot_unavailable" in row["blockers"] and key in snapshots:
            snap_ref = snapshots[key]
            snap_path = root / snap_ref
            if snap_path.is_file():
                row["snapshot_ref"] = snap_ref
                row["snapshot_status"] = "checksum_verified"
                row["blockers"] = [b for b in row["blockers"] if b != "base_snapshot_unavailable"]
                fixed_snap += 1
                changed = True

        if changed:
            row["strict_eligible"] = not row["blockers"]

    after_blockers = Counter(b for r in catalog for b in r["blockers"])
    after_strict = sum(bool(r["strict_eligible"]) for r in catalog)
    report = {
        "mode": "apply" if apply else "dry_run",
        "root": str(root),
        "recovered_repository_metadata": fixed_repo,
        "recovered_sibling_snapshots": fixed_snap,
        "newly_flagged_forks": newly_fork,
        "strict_eligible_before": before_strict,
        "strict_eligible_after": after_strict,
        "blockers_before": dict(before_blockers),
        "blockers_after": dict(after_blockers),
    }
    if not apply:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    if after_strict != before_strict:
        raise RuntimeError(
            "strict_eligible count changed; rebuild derived/training_views.json via provenance/prepare_final_data.py before applying."
        )

    write_json(root / "audit/catalog.json", catalog)

    manifest = read_json(root / "manifest.json")
    manifest["strict_blocker_counts"] = dict(after_blockers)
    manifest["strict_eligible_issues"] = after_strict
    write_json(root / "manifest.json", manifest)

    gaps = read_json(root / "audit/gaps.json")
    gaps["blockers"] = dict(after_blockers)
    write_json(root / "audit/gaps.json", gaps)

    fields = sorted({k for r in catalog for k in r})
    csv_path = root / "issues_inventory.csv"
    csv_tmp = csv_path.with_suffix(".csv.tmp")
    with csv_tmp.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in catalog:
            writer.writerow(
                {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in row.items()}
            )
    csv_tmp.replace(csv_path)

    checksums = read_json(root / "checksums.json")
    for rel in ("audit/catalog.json", "manifest.json", "audit/gaps.json", "issues_inventory.csv"):
        with (root / rel).open("rb") as f:
            checksums[rel] = hashlib.file_digest(f, "sha256").hexdigest()
    write_json(root / "checksums.json", checksums)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("Updated catalog, manifest, gaps, issues_inventory.csv, and checksums.json.")
    print("Run: python validate_final_data.py . --hashes")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Path to final_data directory")
    parser.add_argument("--apply", action="store_true", help="Write reconciled files and refresh checksums.json")
    args = parser.parse_args()
    reconcile(args.root, apply=args.apply)


if __name__ == "__main__":
    main()
