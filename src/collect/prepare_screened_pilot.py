"""Freeze the first 50 eligible new repositories and verified collection handoffs."""
import argparse
import csv
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile

from navigation_exclusions import Exclusions, require_resolved
from navigation_resume import read, write, candidates, selected_rows
from master_navigation_v2 import key, single_root, validate_patch_files
from screening_common import MODEL_REVISION, now, sha, recover_audit, jsonl
from rank_repository_candidates import VERSION
from merge_screening_caches import shards
from expansion_policy import STRICT, EXHAUST, gate_allowed, batch_size_allowed, available_repositories

HANDOFF = "screened-pilot-handoff-v1"
BUDGET_PARTIAL_REASONS = {"screening_request_or_time_budget", "screening_time_budget"}


def verify_files(root, checksums):
    root = Path(root)
    for name, digest in checksums.items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or "\\" in name or ":" in name:
            raise ValueError("unsafe handoff path")
        path = root.joinpath(*relative.parts)
        if (path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root.parent)
                or not path.is_file() or sha(path) != digest):
            raise ValueError("handoff checksum mismatch: " + name)


def protocol_check(protocol):
    expected = dict(model_revision=MODEL_REVISION, embedding_max_tokens=2048, raw_depth=8,
                    max_functions=15000, path_safety_limit=0, protocol="typed-v2-full-source-v1")
    graph = Path(__file__).with_name("typed_call_graph.py").read_bytes().replace(b"\r\n", b"\n")
    import hashlib
    expected["graph_sha256"] = hashlib.sha256(graph).hexdigest()
    if any(protocol.get(k) != v for k, v in expected.items()):
        raise ValueError("screened pilot retrieval protocol mismatch")


def validate_repository(root, prediction, excluded):
    root = Path(root); meta = read(root/"repository.json")
    repo, identity = prediction["repo"], str(prediction["repo_id"])
    if str(meta["id"]) != identity or meta["full_name"].lower() != repo or excluded.matches(identity, repo):
        raise ValueError("handoff repository identity or benchmark overlap")
    if (any(meta.get(k) for k in ("private", "fork", "archived", "disabled"))
            or meta.get("language") != "Python" or not meta.get("has_issues")
            or meta.get("has_pull_requests") is False or meta.get("stargazers_count", 0) < 100
            or meta.get("size", 150001) > 150000):
        raise ValueError("handoff repository quality gate")
    progress, audits = recover_audit(root)
    if (root/"screening_result.json").exists():
        screened = read(root/"screening_result.json")
        if any(screened.get(k) != prediction.get(k) for k in ("repo", "repo_id", "accepted_unique", "input_digest", "status")):
            raise ValueError("ranking differs from cached screening result")
    rows = list(selected_rows(progress.get("rows", [])))
    if len(rows) != prediction["accepted_unique"] or len(rows) > 10:
        raise ValueError("handoff accepted count mismatch")
    if (root/"accepted_issues.jsonl").exists():
        view = [json.loads(s) for s in (root/"accepted_issues.jsonl").read_text(encoding="utf8").splitlines() if s]
        if {r["instance_id"]: r for r in view} != {r["instance_id"]: r for r in rows}:
            raise ValueError("accepted view differs from canonical progress")
    by_pr = {audit["pr_number"]: audit for audit in audits}
    validated = {}
    # Validate every retained accepted variant, including noncanonical duplicates.
    for row in progress.get("rows", []):
        pr = row["pr_number"]; audit = by_pr.get(pr, {})
        if audit.get("status") != "accepted_proxy" or row not in audit.get("rows", []):
            raise ValueError("accepted row missing from successful audit")
        header, detail = audit["pr"], audit["pr_detail"]
        if (str(row["repo_id"]) != identity or row["repo"] != repo
                or row["instance_id"] != key(repo, row["issue_number"], pr, row["base_commit"])
                or any(header[side]["sha"] != row[field] or detail[side]["sha"] != row[field]
                       for side, field in (("base", "base_commit"), ("head", "head_commit")))):
            raise ValueError("accepted row identity or source SHA mismatch")
        issue = row["issue"]
        query = ((issue.get("title") or "")+"\n"+(issue.get("body") or "")).strip()
        if issue.get("state") != "closed" or "pull_request" in issue or not query or row["query"] != query:
            raise ValueError("accepted row issue/query mismatch")
        from master_navigation_v2 import fixing_issues
        if not header.get("merged_at") or row["issue_number"] not in fixing_issues(header, repo):
            raise ValueError("missing merged closing-keyword evidence")
        if pr not in validated:
            validate_patch_files(audit["files"], detail)
            def source(commit, filename):
                return read(root/"source_cache"/(key(repo, commit, filename)+".json"))["text"]
            target, reason = single_root(audit["files"], lambda n: source(row["base_commit"], n),
                                         lambda n: source(row["head_commit"], n))
            if not target:
                raise ValueError("handoff AST validation failed: " + reason)
            validated[pr] = target
        if validated[pr] != row["target"]:
            raise ValueError("handoff target differs from shared AST validator")
    return rows, progress


def choose_batch(ranked, old_ids, old_names, excluded, count, policy=STRICT):
    available = available_repositories(ranked, old_ids, old_names, excluded, policy)
    if len(available) < count:
        raise ValueError(f"HOLD: fewer than {count} eligible new repositories; continue screening")
    return available[:count]


def validate_screening_checkpoint(summary, ranked):
    if (summary["status"] not in ("COMPLETE", "PARTIAL") or summary["repositories"] != 1400
            or summary["ranking_version"] != VERSION or len(ranked) != 1400
            or len({str(r["repo_id"]) for r in ranked}) != 1400
            or any(r["input_digest"] != summary["input_digest"] for r in ranked)):
        raise ValueError("pilot requires the full frozen 1400-repository checkpoint and one input/session")
    partial = [r for r in ranked if r["status"] == "PARTIAL"]
    if (any(r["status"] == "FAILED" for r in ranked)
            or any(r.get("stop_reason") not in BUDGET_PARTIAL_REASONS for r in partial)):
        raise ValueError("non-budget screening failure requires inspection before pilot preparation")
    if bool(partial) != (summary["status"] == "PARTIAL"):
        raise ValueError("screening checkpoint status disagrees with its repository records")
    return partial


def prepare(ranking, screening, frozen, output, cache_provenance, *, count=50,
            scope="screened_pilot", baseline=None, baseline_run=None, gate=None, batch_id=None):
    ranking, screening, frozen, output = map(Path, (ranking, screening, frozen, output))
    verify_files(ranking, read(ranking/"checksums.json"))
    summary = read(ranking/"screening_summary.json")
    ranked = [json.loads(s) for s in (ranking/"repository_ranking.jsonl").read_text(encoding="utf8").splitlines() if s]
    partial = validate_screening_checkpoint(summary, ranked)
    policy = gate.get("execution_policy", STRICT) if gate else STRICT
    if scope == "screened_pilot":
        if count != 50 or gate is not None:
            raise ValueError("pilot requires exactly 50 repositories")
    elif scope == "screened_expansion":
        if (not batch_size_allowed(count, policy) or not gate or not gate_allowed(gate, policy)
                or gate.get("verified") is not True or gate.get("input_digest") != summary["input_digest"]
                or gate.get("ranking_sha256") != sha(ranking/"repository_ranking.jsonl")):
            raise ValueError("full expansion requires a verified PASS gate and a batch of 50-100 repositories")
    else:
        raise ValueError("unknown screened collection scope")
    baseline = Path(baseline) if baseline is not None else frozen/"baseline"
    report = read(baseline/"summary.json")
    protocol_check(report["retrieval_protocol"])
    if any(report[k] for k in ("missing_shards", "backlog_pending", "integrity_errors", "benchmark_overlap")):
        raise ValueError("baseline is incomplete")
    if report["selected_unique_issues"] >= 1000:
        raise ValueError("selected goal reached; stop expansion")
    if scope == "screened_expansion" and (gate.get("baseline_sha256") != sha(baseline/"unique_issues.jsonl")
            or gate.get("baseline_inventory_sha256") != sha(baseline/"inventory.csv")):
        raise ValueError("expansion baseline changed after scale gate verification")
    excluded_manifest = read(frozen/"exclusions.json"); require_resolved(excluded_manifest)
    excluded = Exclusions([excluded_manifest])
    with (baseline/"inventory.csv").open(encoding="utf8", newline="") as stream:
        old = [r for r in csv.DictReader(stream) if r["collection_status"] != "unstarted"]
    old_ids = {r["repo_id"] for r in old}; old_names = {r["repo"].lower() for r in old}
    with (baseline/"unique_issues.jsonl").open(encoding="utf8") as stream:
        for line in stream:
            if line.strip():
                previous = json.loads(line)["row"]
                old_ids.add(str(previous["repo_id"])); old_names.add(previous["repo"].lower())
    selected = choose_batch(ranked, old_ids, old_names, excluded, count, policy)
    if output.exists():
        raise ValueError("frozen pilot output must not exist")
    cache_shards = shards(screening)
    provenance = {}
    # Earlier input first, newer overlay last; pin the physical downloaded artifact.
    for path in cache_provenance:
        source = read(path)
        for artifact in source["artifacts"]:
            provenance[artifact["name"]] = {"run_id": str(source["run_id"]), "head_sha": source["head_sha"],
                                          **{k: artifact[k] for k in ("id", "name", "digest", "size_in_bytes")}}
    ordered = sorted(selected, key=lambda r: r["repo"])
    with tempfile.TemporaryDirectory(prefix="screened-pilot-", dir=output.parent) as temporary:
        stage = Path(temporary)/"ready"; stage.mkdir()
        master = stage/"master-input"; master.mkdir()
        manifest = {"schema": HANDOFF, "created_at": now(), "count": count, "quota": 10, "scope": scope,
                    "source_screening_status": summary["status"], "deferred_repository_count": len(partial),
                    "source_completion_policy": "Selected repositories must be eligible and complete; unrelated budget-partial checkpoints are retained.",
                    "baseline_run": str(baseline_run or read(frozen/"session.json")["baseline_run"]),
                    "input_digest": summary["input_digest"], "ranking_version": VERSION,
                    "ranking_sha256": sha(ranking/"repository_ranking.jsonl"),
                    "baseline_sha256": sha(baseline/"unique_issues.jsonl"),
                    "baseline_inventory_sha256": sha(baseline/"inventory.csv"),
                    "retrieval_protocol": report["retrieval_protocol"], "repositories": selected}
        if gate is not None:
            manifest["scale_gate"] = gate
            manifest["execution_policy"] = policy
            if policy == EXHAUST:
                manifest["source_completion_policy"] = "Resume budget-partial and low-yield caches; complete every selected repository within the frozen collection scope."
        assigned = {}
        if (frozen/"assigned_repositories.json").exists():
            assigned.update({str(r["repo_id"]): r for r in read(frozen/"assigned_repositories.json")})
        for r in ranked:
            assigned[str(r["repo_id"])] = {"repo_id": str(r["repo_id"]), "repo": r["repo"], "aliases": r.get("aliases", [])}
        write(master/"assigned_repositories.json", list(assigned.values()))
        for shard in range(20):
            handoff = stage/"handoff"/str(shard); handoff.mkdir(parents=True)
            entries = []
            for prediction in ordered[shard::20]:
                source_shard = prediction["cache_shard"]; source = cache_shards[source_shard]
                if key(read(source/"input_provenance.json")) != summary["input_digest"]:
                    raise ValueError("cache session differs from frozen ranking")
                artifact = provenance.get(f"screening-cache-{source_shard}")
                if not artifact or not artifact["digest"]:
                    raise ValueError("missing physical cache artifact provenance")
                repo_cache = source/"repos"/str(prediction["repo_id"])
                rows, _ = validate_repository(repo_cache, prediction, excluded)
                target = handoff/"repos"/prediction["repo"].replace("/", "__")
                shutil.copytree(repo_cache, target)
                # Screening never claims full collection completion.
                (target/"collection.json").unlink(missing_ok=True)
                entries.append({"prediction": prediction, "cache_artifact": artifact,
                                "canonical_instance_ids": [r["instance_id"] for r in rows]})
            checksums = {p.relative_to(handoff).as_posix(): sha(p) for p in handoff.rglob("*") if p.is_file()}
            write(handoff/"handoff.json", {"schema": HANDOFF, "shard_index": shard, "shard_count": 20,
                  "input_digest": summary["input_digest"], "retrieval_protocol": report["retrieval_protocol"],
                  "baseline_sha256": manifest["baseline_sha256"], "repositories": entries, "sha256": checksums})
        (master/"candidates.txt").write_text("".join(r["repo"]+"\n" for r in ordered), encoding="utf8")
        shutil.copy2(frozen/"exclusions.json", master/"exclusions.json")
        shutil.copy2(frozen/"model_revision.txt", master/"model_revision.txt")
        if (master/"model_revision.txt").read_text().strip() != MODEL_REVISION:
            raise ValueError("frozen pilot model revision differs")
        write(master/"pilot_manifest.json", manifest)
        write(master/"batch.json", {"batch_id": batch_id or "expansion-screened-pilot-001", "scope": scope,
              "screening_handoff_schema": HANDOFF, "max_issues_per_repo": 10, "candidate_count": count,
              "candidate_file_sha256": sha(master/"candidates.txt"), "baseline_selected": report["selected_unique_issues"],
              "pilot_manifest_sha256": sha(master/"pilot_manifest.json")})
        shutil.copytree(baseline, stage/"navigation-baseline")
        shutil.copytree(ranking, stage/"ranking")
        stage.replace(output)
    return manifest


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("ranking", "screening", "frozen", "output"): p.add_argument("--"+name, required=True)
    p.add_argument("--cache-provenance", nargs="+", required=True)
    a = p.parse_args(); result = prepare(a.ranking, a.screening, a.frozen, a.output, a.cache_provenance)
    print(json.dumps({"status": "FROZEN", "count": result["count"], "input_digest": result["input_digest"]}))
