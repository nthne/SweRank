"""Validate a frozen screened pilot shard before installing its collection cache."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile

from navigation_exclusions import Exclusions, require_resolved
from navigation_resume import read, write, candidates, candidate_digest
from prepare_screened_pilot import HANDOFF, verify_files, protocol_check, validate_repository
from screening_common import sha


def apply(source, master_input, output):
    source, master_input, output = map(Path, (source, master_input, output))
    handoff, batch = read(source/"handoff.json"), read(master_input/"batch.json")
    manifest = read(master_input/"pilot_manifest.json"); config = read(output/"config.json")
    if (batch.get("screening_handoff_schema") != HANDOFF or handoff["schema"] != HANDOFF
            or manifest["schema"] != HANDOFF or batch["max_issues_per_repo"] != 10
            or sha(master_input/"pilot_manifest.json") != batch["pilot_manifest_sha256"]
            or sha(master_input/"candidates.txt") != batch["candidate_file_sha256"]):
        raise ValueError("invalid frozen screened pilot contract")
    protocol_check(handoff["retrieval_protocol"])
    protocol = handoff["retrieval_protocol"]
    if (config["shard_index"] != handoff["shard_index"] or config["shard_count"] != 20
            or handoff["shard_count"] != 20 or config["max_issues_per_repo"] != 10
            or config["candidate_digest"] != candidate_digest(master_input/"candidates.txt")
            or any(config.get(k) != protocol[k] for k in ("model_revision", "embedding_max_tokens", "raw_depth", "max_functions", "path_safety_limit", "protocol", "graph_sha256"))
            or handoff["baseline_sha256"] != manifest["baseline_sha256"]
            or handoff["input_digest"] != manifest["input_digest"]):
        raise ValueError("pilot shard/protocol/input mismatch")
    assigned = set(candidates(master_input/"candidates.txt")[config["shard_index"]::20])
    entries = handoff["repositories"]
    if len(entries) != len(assigned) or {e["prediction"]["repo"] for e in entries} != assigned:
        raise ValueError("handoff shard assignment mismatch")
    predictions = {str(r["repo_id"]): r for r in manifest["repositories"]}
    exclusions = read(master_input/"exclusions.json"); require_resolved(exclusions); excluded = Exclusions([exclusions])
    verify_files(source, handoff["sha256"])
    actual = {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file() and p != source/"handoff.json"}
    if actual != set(handoff["sha256"]):
        raise ValueError("unexpected or unpinned handoff files")
    if (output/"repos").exists() or (output/"screening_handoff.json").exists():
        raise ValueError("handoff applies only to a fresh configured shard")
    with tempfile.TemporaryDirectory(prefix="pilot-handoff-", dir=output) as temporary:
        stage = Path(temporary)/"repos"; stage.mkdir()
        for entry in entries:
            prediction = entry["prediction"]; identity = str(prediction["repo_id"])
            if prediction != predictions.get(identity):
                raise ValueError("handoff predictions changed after freezing")
            repo = prediction["repo"]; cached = source/"repos"/repo.replace("/", "__")
            rows, progress = validate_repository(cached, prediction, excluded)
            if [r["instance_id"] for r in rows] != entry["canonical_instance_ids"]:
                raise ValueError("handoff canonical rows changed")
            target = stage/repo.replace("/", "__"); shutil.copytree(cached, target)
            marker = {"schema": HANDOFF, "repo_id": identity, "input_digest": manifest["input_digest"],
                      "confirmed_from_cache": len(rows), "canonical_instance_ids": entry["canonical_instance_ids"],
                      "cache_artifact": entry["cache_artifact"]}
            write(target/"screening_handoff.json", marker)
            # Keep every variant as raw evidence; evaluator chooses the canonical row.
            for row in progress.get("rows", []):
                write(target/"issues"/row["instance_id"]/"issue.json", row)
            if len(rows) == 10:
                write(target/"collection.json", {**progress, "report": {"repo": repo, "status": "eligible",
                      "issues": 10, "prs_inspected": progress["prs_inspected"], "stop_reason": "quota_reached",
                      "all_history_complete": False, "accepted_from_screening_cache": 10}})
            else:
                (target/"collection.json").unlink(missing_ok=True)
        stage.replace(output/"repos")
    write(output/"screening_handoff.json", {"schema": HANDOFF, "repositories": len(entries),
          "input_digest": manifest["input_digest"], "handoff_sha256": sha(source/"handoff.json")})
    return len(entries)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "master-input", "output"): p.add_argument("--"+name, required=True)
    a = p.parse_args(); print(json.dumps({"installed": apply(a.source, a.master_input, a.output)}))
