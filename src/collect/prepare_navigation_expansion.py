"""Freeze a verified discovery batch into the master-input contract used by manual CI."""
import argparse
import hashlib
import shutil
from pathlib import Path
from navigation_resume import read, write
from navigation_exclusions import Exclusions, require_resolved


def prepare(discovery, baseline, exclusions, revision, output, batch_id):
    discovery, baseline, output = Path(discovery), Path(baseline), Path(output)
    report, meta = read(baseline / "summary.json"), read(discovery / "discovery_metadata.json")
    if report.get("backlog_pending") != 0 or report.get("missing_shards") or report.get("integrity_errors"):
        raise ValueError("backlog must be reconciled across every shard before expansion")
    if report["selected_unique_issues"] >= 1000:
        raise ValueError("selected goal reached; stop expansion")
    if meta["status"] != "COMPLETE" or meta["candidate_count"] != meta["requested"]:
        raise ValueError("discovery is partial")
    if not batch_id.startswith("expansion-") or not Path(revision).read_text().strip():
        raise ValueError("invalid batch ID or missing frozen model revision")
    if output.exists():raise ValueError("frozen output must not exist")
    manifest = read(exclusions); Exclusions([manifest])
    require_resolved(manifest)
    if meta["exclusions_sha256"] != hashlib.sha256(Path(exclusions).read_bytes()).hexdigest():
        raise ValueError("exclusions changed after discovery")
    if Path(revision).read_text().strip() != report["retrieval_protocol"]["model_revision"]:
        raise ValueError("model revision changed")
    source = discovery / f"candidate_repositories_{meta['requested']}.txt"
    if hashlib.sha256(source.read_bytes()).hexdigest() != meta["sha256"][source.name]:
        raise ValueError("candidate list checksum mismatch")
    output.mkdir(parents=True)
    shutil.copy2(source, output / "candidates.txt")
    shutil.copy2(exclusions, output / "exclusions.json")
    shutil.copy2(revision, output / "model_revision.txt")
    write(output / "batch.json", {"batch_id": batch_id, "max_issues_per_repo": 10,
          "candidate_count": meta["candidate_count"], "candidate_file_sha256": meta["sha256"][source.name],
          "baseline_selected": report["selected_unique_issues"]})
    write(output / "input_provenance.json", {"batch_id": batch_id,
          "baseline_sha256": hashlib.sha256((baseline / "unique_issues.jsonl").read_bytes()).hexdigest(),
          "discovery_sha256": hashlib.sha256((discovery / "discovery_metadata.json").read_bytes()).hexdigest()})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("discovery", "baseline", "exclusions", "revision", "output", "batch-id"):p.add_argument("--" + name, required=True)
    a = p.parse_args(); prepare(a.discovery, a.baseline, a.exclusions, a.revision, a.output, a.batch_id)
