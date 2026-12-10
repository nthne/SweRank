"""Validate and merge immutable navigation artifacts without trusting completion markers."""
import argparse
import gzip
import hashlib
import json
import math
import shutil
import tarfile
from collections import Counter
from pathlib import Path
from navigation_quarantine import validate_quarantine


def read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def candidates(path):
    return sorted({s.strip().lower() for s in Path(path).read_text(encoding="utf8").splitlines()
                   if s.strip() and not s.strip().startswith("#")})


def candidate_digest(path):
    return hashlib.sha256(("\n".join(candidates(path)) + "\n").encode()).hexdigest()


CONFIG_KEYS = ("schema", "model", "model_revision", "embedding_max_tokens", "raw_depth",
               "shard_count", "shard_index", "max_prs", "max_issues_per_repo", "pr_pages",
               "min_stars", "max_size_kb", "max_functions", "path_safety_limit")


def compatible(config, expected):
    return all(config.get(k) == expected.get(k) for k in CONFIG_KEYS)


def validate_result(directory, tokens=2048, archive_root=None, snapshot_cache=None):
    """Check data, graph/path consistency and snapshot before accepting a completion marker."""
    d = Path(directory)
    try:
        r, row = read(d / "result.json"), read(d / "issue.json")
        for k in ("instance_id", "repo_id", "repo", "issue_number", "target", "base_commit"):
            if r[k] != row[k]:
                raise ValueError("identity mismatch: " + k)
        if d.name != r["instance_id"] or r["model_max_tokens"] != tokens or not r["enumeration_complete"]:
            raise ValueError("incomplete or incompatible result")
        graph = read(d / "graph.json")
        nodes = {n["id"] for n in graph["nodes"]}
        edges = {(e["source"], e["target"]) for e in graph["edges"]}
        if len(nodes) != len(graph["nodes"]) or any(a not in nodes or b not in nodes for a, b in edges):
            raise ValueError("invalid graph")
        ranking = read(d / "ranking.json")
        if len({n for n, _ in ranking}) != len(ranking) or any(n not in nodes or not math.isfinite(v) for n, v in ranking):
            raise ValueError("invalid ranking")
        scope_missing = r.get("case") == "target_missing"
        if scope_missing:
            from navigation_scope import excluded_target
            from et1_single_root_paths import is_source
            scope = excluded_target(row["target"])
            if (scope is None or r.get("graph_scope_exclusion") != scope
                    or row["target"] in nodes or r.get("target_rank") is not None
                    or r.get("canonical") is not None or r.get("multihop") is not None
                    or r.get("multihop_eligible") is not False
                    or r.get("raw_paths") != 0 or r.get("hop_counts") != {}
                    or r.get("diagnostics") != ["target_excluded_by_graph_scope"]):
                raise ValueError("invalid excluded-target diagnostic")
            production = {n["id"] for n in graph["nodes"] if is_source(n["path"])}
            if not production or {n for n, _ in ranking} != production:
                raise ValueError("excluded-target ranking does not cover the production corpus")
        elif row["target"] not in {n for n, _ in ranking}:
            raise ValueError("target absent from ranking")
        ranks = {n:i+1 for i,(n,_) in enumerate(ranking)}
        if r.get("target_rank") != ranks.get(row["target"]):
            raise ValueError("target rank mismatch")
        files = read(d / "file_ranking.json")
        if not isinstance(files, list) or any(not math.isfinite(v) for _, v in files):
            raise ValueError("invalid file ranking")
        count, hops, seen_paths = 0, Counter(), set()
        with gzip.open(d / "paths.jsonl.gz", "rt", encoding="utf8") as stream:
            for line in stream:
                if scope_missing:
                    raise ValueError("excluded target cannot have enumerated graph paths")
                p = json.loads(line)
                ns = p["nodes"]
                if (not ns or ns[-1] != row["target"] or len(ns) != len(set(ns))
                        or p["instance_id"] != row["instance_id"] or p["base_commit"] != row["base_commit"]
                        or p["hops"] != len(ns)-1 or any(n not in nodes for n in ns)
                        or any(pair not in edges for pair in zip(ns, ns[1:]))):
                    raise ValueError("invalid path")
                if (tuple(ns) in seen_paths or p.get("target") != row["target"]
                        or p.get("entry_rank") != ranks.get(ns[0])
                        or p.get("target_rank") != ranks[row["target"]] or p.get("case") != r["case"]):
                    raise ValueError("path ranking/identity mismatch")
                seen_paths.add(tuple(ns))
                count += 1
                hops[str(p["hops"])] += 1
        if count != r["raw_paths"] or dict(hops) != r["hop_counts"]:
            raise ValueError("path count mismatch")
        if r.get("multihop"):
            features, labels = read(d / "decision_features.json"), read(d / "teacher_labels.json")
            if len(features) != r["multihop"]["hops"] or [x["state_id"] for x in features] != [x["state_id"] for x in labels]:
                raise ValueError("invalid teacher data")
        snap = read(d / "snapshot.json")
        if Path(snap["file"]).name != snap["file"] or snap["commit"] != row["base_commit"]:
            raise ValueError("invalid snapshot identity")
        archive = (Path(archive_root) if archive_root else d.parent.parent / "snapshots") / snap["file"]
        stat = archive.stat()
        cache_key = (str(archive.resolve()), stat.st_size, stat.st_mtime_ns)
        checksum = snapshot_cache.get(cache_key) if snapshot_cache is not None else None
        if checksum is None:
            with archive.open("rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            if snapshot_cache is not None:snapshot_cache[cache_key] = checksum
        if checksum != snap["sha256"] or archive.stat().st_size != snap["bytes"]:
            raise ValueError("snapshot checksum mismatch")
        if scope_missing:
            from navigation_scope import validate_excluded_source
            scope_key = ("excluded-target-source", checksum, row["target"])
            if snapshot_cache is None or scope_key not in snapshot_cache:
                validate_excluded_source(archive, row)
                if snapshot_cache is not None:snapshot_cache[scope_key] = True
        return True, "valid"
    except (OSError, ValueError, KeyError, TypeError, EOFError, SyntaxError, tarfile.TarError) as exc:
        return False, str(exc)


def selected_rows(rows):
    seen = set()
    for row in sorted(rows, key=lambda r: (r["issue_number"], r.get("pr_merged_at") or "~", r["pr_number"],r["instance_id"])):
        identity = (row["repo_id"], row["issue_number"])
        if identity not in seen:
            seen.add(identity)
            yield row


def restore_plan(source_candidates, target_candidates, shard, count):
    """Map a frozen destination shard back to every contributing ORIGINAL source shard."""
    wanted = set(candidates(target_candidates)[shard::count])
    return sorted({i % count for i, repo in enumerate(candidates(source_candidates)) if repo in wanted})


def merge(sources, output, expected, repos_file, excluded, repartition=False):
    """Sources contain shard/ and input/ downloaded from the SAME run by the restore action."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    fingerprint = candidate_digest(repos_file)
    allowed = set(candidates(repos_file)[expected["shard_index"]::expected["shard_count"]]) - set(excluded)
    log, checkpoints, covered, backlog_state = [], {}, set(), None
    for source in map(Path, sources):
        if not (source / "shard" / "config.json").exists():
            log.append({"source": str(source), "status": "missing_shard"})
            continue
        config = read(source / "shard" / "config.json")
        source_fingerprint = candidate_digest(source / "input" / "candidates.txt")
        comparison = {**expected, "shard_index":config["shard_index"]} if repartition else expected
        if (not compatible(config, comparison) or (not repartition and source_fingerprint != fingerprint)
                or (source / "input" / "model_revision.txt").read_text().strip() != expected["model_revision"]
                or config.get("candidate_digest", source_fingerprint) != source_fingerprint):
            log.append({"source": str(source), "status": "incompatible"})
            continue
        # Do not accept an unknown graph/corpus implementation as equivalent to legacy V2.
        if config.get("protocol", "typed-v2-full-source-v1") != "typed-v2-full-source-v1":
            raise ValueError("unknown graph/corpus protocol")
        if config.get("graph_sha256"):
            if config["graph_sha256"] != expected.get("graph_sha256"):
                raise ValueError("graph implementation mismatch")
        elif (source / "provenance.json").exists():
            if read(source / "provenance.json")["head_sha"] not in (
                    "841b0da32b001149c439a9de5326b97ac59f924a", "155225d8d7498498b484938ede5122f3cec065c5"):
                raise ValueError("unrecognized legacy graph implementation")
        original_shard = set(candidates(source / "input" / "candidates.txt")[config["shard_index"]::config["shard_count"]])
        covered.update(original_shard)
        saved_backlog = source / "shard" / "backlog_status.json"
        if (backlog_state is None and saved_backlog.exists() and source_fingerprint == fingerprint
                and config["shard_index"] == expected["shard_index"]):
            state = read(saved_backlog)
            if state.get("scope") == "evaluation_backlog":
                backlog_state = state
        for rd in sorted((source / "shard" / "repos").glob("*")):
            if not rd.is_dir() or not (rd / "repository.json").exists():
                continue
            meta = read(rd / "repository.json")
            full = meta["full_name"].lower()
            if not any(repo.replace("/", "__") == rd.name for repo in original_shard):
                raise ValueError("repository is not assigned to its original source shard")
            # Candidate aliases are verified against saved canonical metadata, never decoded as identity.
            aliases = [repo for repo in allowed if repo.replace("/", "__") == rd.name]
            if full in excluded or (hasattr(excluded,"matches") and excluded.matches(meta["id"],full)) or not aliases:
                log.append({"source": str(source), "repo": full, "status": "excluded_or_unassigned"})
                continue
            target = output / "repos" / aliases[0].replace("/", "__")
            if (target / "repository.json").exists() and read(target / "repository.json")["id"] != meta["id"]:
                raise ValueError("repository ID conflict")
            write(target / "repository.json", meta)
            state = checkpoints.setdefault(target, {"rows": {}, "done": set(), "audits": {}, "states": []})
            progress = read(rd / "collection_progress.json") if (rd / "collection_progress.json").exists() else {}
            for name in ("collection_progress.json", "collection.json"):
                if (rd / name).exists():
                    c = read(rd / name)
                    if name == "collection.json" and "processed_prs" not in c:
                        c["processed_prs"] = progress.get("processed_prs", [])
                    state["states"].append(c)
                    state["done"].update(c.get("processed_prs", []))
                    for row in c["rows"]:
                        if row["repo_id"] != meta["id"] or row["repo"].lower() != full:
                            raise ValueError("collection identity conflict")
                        state["rows"].setdefault(row["instance_id"], row)
            audit = rd / "pr_audit.jsonl"
            if audit.exists():
                for line in audit.read_text(encoding="utf8").splitlines():
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue  # An interrupted final append is not a committed PR.
                    state["audits"].setdefault(rec["pr_number"], rec)
                    for row in rec.get("rows", []):
                        if row["repo_id"] != meta["id"] or row["repo"].lower() != full:
                            raise ValueError("audit row identity conflict")
                        state["rows"].setdefault(row["instance_id"], row)
                    # Old accepted audit appends may precede the durable rows checkpoint.
                    if rec.get("status") != "accepted_proxy" or "rows" in rec:
                        state["done"].add(rec["pr_number"])
            for issue_dir in sorted((rd / "issues").glob("*")):
                if not issue_dir.is_dir():
                    continue
                if (issue_dir / "issue.json").exists():
                    row = read(issue_dir / "issue.json")
                    if row["repo_id"] != meta["id"] or row["repo"].lower() != full:
                        raise ValueError("orphan issue identity conflict")
                    state["rows"].setdefault(row["instance_id"], row)
                valid, reason = validate_result(issue_dir, expected["embedding_max_tokens"])
                quarantined, _ = validate_quarantine(issue_dir, expected["max_functions"])
                dest = target / "issues" / issue_dir.name
                if valid or quarantined:
                    if not (validate_result(dest, expected["embedding_max_tokens"])[0] or validate_quarantine(dest,expected["max_functions"])[0]):
                        snap = read(issue_dir / "snapshot.json")
                        archive = target / "snapshots" / (snap["commit"] + "-" + snap["sha256"] + ".tar.gz")
                        archive.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(rd / "snapshots" / snap["file"], archive)
                        shutil.copytree(issue_dir, dest, dirs_exist_ok=True)
                        write(dest / "snapshot.json", {**snap, "file": archive.name})
                        write(dest / "restored.json", {"source": str(source), "instance_id": issue_dir.name})
                    log.append({"source": str(source), "instance_id": issue_dir.name, "status": "restored_quarantine" if quarantined else "restored_result"})
                    frozen_row = read(dest / "issue.json")
                    previous_row = state["rows"].get(issue_dir.name)
                    if previous_row and previous_row != frozen_row:
                        alternatives = target / "collection_row_alternatives.jsonl"
                        with alternatives.open("a", encoding="utf8") as stream:
                            stream.write(json.dumps({"source":str(source), "row":previous_row}) + "\n")
                    state["rows"][issue_dir.name] = frozen_row
                else:
                    log.append({"source": str(source), "instance_id": issue_dir.name, "status": "recompute", "reason": reason})
                    if not dest.exists():
                        shutil.copytree(issue_dir, dest)
                        if (dest / "result.json").exists():
                            (dest / "result.json").replace(dest / "invalid_result.json")
                        (dest / "restored.json").unlink(missing_ok=True)
                        # Preserve an unfinished issue's source snapshot when independently intact.
                        if (issue_dir / "snapshot.json").exists():
                            snap = read(issue_dir / "snapshot.json")
                            archive = rd / "snapshots" / Path(snap["file"]).name
                            if archive.exists():
                                with archive.open("rb") as stream:
                                    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                                if checksum == snap["sha256"]:
                                    saved = target / "snapshots" / (snap["commit"] + "-" + checksum + ".tar.gz")
                                    saved.parent.mkdir(parents=True, exist_ok=True)
                                    shutil.copy2(archive, saved)
                                    write(dest / "snapshot.json", {**snap, "file": saved.name})
            cache = rd / "embedding_cache"
            if cache.exists():
                import sqlite3
                from contextlib import closing
                cache_dest = target / "embedding_cache"
                cache_dest.mkdir(parents=True, exist_ok=True)
                if (cache / "vectors.sqlite3").exists():
                    with closing(sqlite3.connect(cache / "vectors.sqlite3")) as src, closing(sqlite3.connect(cache_dest / "vectors.sqlite3")) as dst:
                        dst.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, data BLOB, sha TEXT)")
                        for k, data, checksum in src.execute("SELECT key, data, sha FROM vectors"):
                            if hashlib.sha256(data).hexdigest() == checksum:
                                dst.execute("INSERT OR IGNORE INTO vectors VALUES (?,?,?)", (k, data, checksum))
                        dst.commit()
            # Keep one frozen PR page sequence; mixing page numbers from distinct runs can skip PRs.
            for name in ("pr_pages", "source_cache", "graph_cache"):
                if (rd / name).exists() and not (target / name).exists():
                    shutil.copytree(rd / name, target / name)
            if (rd / "screening_handoff.json").exists():
                # Screening caches are one frozen session; preserve every successful response.
                marker = read(rd / "screening_handoff.json")
                saved = target / "screening_handoff.json"
                if saved.exists() and read(saved) != marker:
                    raise ValueError("conflicting screened pilot handoff provenance")
                write(saved, marker)
                for folder in ("pr_pages", "source_cache", "api_cache"):
                    for cached in (rd / folder).glob("*.json"):
                        dest = target / folder / cached.name
                        if dest.exists() and dest.read_bytes() != cached.read_bytes():
                            raise ValueError("conflicting frozen screening cache")
                        if not dest.exists():
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(cached, dest)
                counters = rd / "pilot_api_attempts.json"
                saved_counters = target / "pilot_api_attempts.json"
                if counters.exists() and (not saved_counters.exists() or read(counters).get("http_attempts_total", 0) >= read(saved_counters).get("http_attempts_total", 0)):
                    shutil.copy2(counters, saved_counters)
    for target, state in checkpoints.items():
        audits = list(state["audits"].values())
        counts = Counter(r.get("reason", "").split(":")[0] for r in audits if r.get("status") == "rejected")
        c = {"repo": read(target / "repository.json")["full_name"].lower(),
             "rows": list(state["rows"].values()), "processed_prs": sorted(state["done"]),
             "prs_inspected": len(state["done"]), "rejections": dict(counts)}
        write(target / "collection_progress.json", c)
        # Only keep collection completion when its PR set contains ALL reconciled work.
        complete = [s for s in state["states"] if "report" in s and
                    set(s.get("processed_prs", [])) >= state["done"]]
        if complete:
            c["report"] = {**complete[0]["report"], "issues": len(c["rows"]), "prs_inspected": c["prs_inspected"], "rejections": c["rejections"]}
            write(target / "collection.json", c)
        (target / "pr_audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in audits), encoding="utf8")
    write(output / "resume_manifest.json", {"candidate_digest": fingerprint, "events": log,
          "missing_candidate_coverage":sorted(allowed-covered)})
    handoffs = list(output.glob("repos/*/screening_handoff.json"))
    if handoffs:
        digests = {read(p)["input_digest"] for p in handoffs}
        if len(digests) != 1:
            raise ValueError("mixed screened pilot sessions")
        write(output / "screening_handoff.json", {"schema": "screened-pilot-handoff-v1",
              "repositories": len(handoffs), "input_digest": next(iter(digests)), "restored": True})
    if backlog_state is not None:
        # run_backlog checks the identity digest before reusing these cumulative counters.
        write(output / "backlog_status.json", backlog_state)
    print("RESTORED RESULTS", len(list(output.glob("repos/*/issues/*/restored.json"))), flush=True)
    return log


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--sources", nargs="+", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--candidates", required=True)
    p.add_argument("--exclusions", required=True)
    p.add_argument("--repartition", action="store_true")
    p.add_argument("--require-coverage", action="store_true", help="Reject missing source artifacts for any assigned candidate")
    a = p.parse_args()
    from navigation_exclusions import Exclusions
    events = merge(a.sources, a.output, read(a.config), a.candidates, Exclusions([read(a.exclusions)]), a.repartition)
    if a.require_coverage and read(Path(a.output)/"resume_manifest.json")["missing_candidate_coverage"]:
        raise SystemExit("Missing source shard coverage; recover compatible artifacts before evaluating backlog")
    if any(e["status"] == "incompatible" for e in events):
        raise SystemExit("Incompatible source artifacts; preserved sources must be reported separately")
