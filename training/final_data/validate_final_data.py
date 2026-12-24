"""Independently verify the assembled corpus, splits, action masks and GDCR labels."""
import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq


def rows(path, columns=None):
    for batch in pq.ParquetFile(path).iter_batches(batch_size=4096, columns=columns):
        yield from batch.to_pylist()


def validate(root, hashes=False):
    root = Path(root)
    catalog = json.loads((root / "audit/catalog.json").read_text(encoding="utf-8"))
    issues = {r["issue_id"]: r for r in catalog}
    assert len(issues) == len(catalog), "Duplicate immutable issue IDs"
    assert len({(r["repo_id"], r["issue_number"]) for r in catalog}) == len(catalog), "Duplicate stable issue identity"
    exclusions = json.loads((root / "benchmark_exclusions.json").read_text(encoding="utf-8"))
    excluded_names = {n.lower() for n in exclusions["excluded_repos"]}
    excluded_ids = {str(n) for n in exclusions["excluded_repo_ids"]}
    assert all(r["repo"].lower() not in excluded_names and r["repo_id"] not in excluded_ids for r in catalog)
    split_groups, split_issues, repo_splits = {}, {}, {}
    for split in ("train", "val", "test"):
        info = json.loads((root / f"splits/{split}.json").read_text(encoding="utf-8"))
        split_groups[split] = set(info["repo_groups"])
        split_issues[split] = set(info["issue_ids"])
        for iid in info["issue_ids"]:
            assert iid in issues and issues[iid]["split"] == split
            previous = repo_splits.setdefault(issues[iid]["repo_id"], split)
            assert previous == split, "Repository split leakage"
    for a, b in (("train", "val"), ("train", "test"), ("val", "test")):
        assert not split_groups[a] & split_groups[b], "Fork/duplicate group leakage"
        assert not split_issues[a] & split_issues[b]
    assert set.union(*split_issues.values()) == set(issues)
    views = json.loads((root / "derived/training_views.json").read_text(encoding="utf-8"))
    for family, splits in views["families"].items():
        for split, cohorts in splits.items():
            for cohort, ids in cohorts.items():
                if not isinstance(ids, list):
                    continue
                assert len(ids) == len(set(ids)) and set(ids) <= split_issues[split]
                if family == "strict":
                    assert all(issues[i]["strict_eligible"] and not issues[i]["blockers"] for i in ids)
            if split == "train":
                assert len(cohorts["D12-match"]) == len(cohorts["D123-match"])
            else:
                for cohort in ("D12-full", "D12-match", "D123-match", "D123-aux"):
                    assert cohorts[cohort] == cohorts["D123-full"], "Evaluation cohort must retain all cases and identical membership"
                assert not cohorts["auxiliary_issue_ids"], "Oracle auxiliary seeds cannot enter validation/test inference"
                if family == "provisional":
                    assert set(cohorts["D123-full"]) == split_issues[split], "End-to-end evaluation dropped coverage failures"
    nodes, production, edges, outgoing, incoming = defaultdict(set), defaultdict(set), defaultdict(set), defaultdict(lambda: defaultdict(set)), defaultdict(lambda: defaultdict(set))
    function_indices = defaultdict(dict)
    function_count = 0
    for row in rows(root / "raw/functions.parquet", ["graph_id", "node_id", "production_eligible", "source_code", "source_code_sha256", "embedding_index"]):
        g, n = row["graph_id"], row["node_id"]
        assert n not in nodes[g], "Duplicate graph node"
        nodes[g].add(n)
        if row["production_eligible"]:
            production[g].add(n)
        if row["embedding_index"] is not None:
            function_indices[g][n] = row["embedding_index"]
        assert hashlib.sha256(row["source_code"].encode()).hexdigest() == row["source_code_sha256"]
        function_count += 1
    for row in rows(root / "raw/graph_edges.parquet", ["graph_id", "source", "target"]):
        g, u, v = row["graph_id"], row["source"], row["target"]
        assert u in nodes[g] and v in nodes[g]
        edges[g].add((u, v))
        if u in production[g] and v in production[g]:
            outgoing[g][u].add(v)
            incoming[g][v].add(u)
    rankings = defaultdict(dict)
    for row in rows(root / "raw/retrieval_rankings.parquet", ["issue_id", "node_id", "rank", "similarity"]):
        iid = row["issue_id"]
        assert iid in issues, "Orphan ranking"
        assert row["node_id"] not in rankings[iid]
        rankings[iid][row["node_id"]] = (row["rank"], row["similarity"])
    target_rows = list(rows(root / "teacher/targets.parquet"))
    targets = {r["issue_id"]: r["target"] for r in target_rows}
    assert len(target_rows) == len(targets) == len(issues) and set(targets) == set(issues), "Duplicate/missing target rows"
    distances = {}
    for iid, issue in issues.items():
        g, target = issue["graph_id"], targets[iid]
        assert set(rankings[iid]) == production[g], "Incomplete full-corpus ranking"
        order = sorted(rankings[iid], key=lambda n: rankings[iid][n][0])
        assert [rankings[iid][n][0] for n in order] == list(range(1, len(order) + 1))
        assert order == sorted(order, key=lambda n: (-rankings[iid][n][1], n))
        if target not in production[g]:
            assert issue["case"] == "target_missing" and not issue["structural_eligible"]
            distances[iid] = {}
            continue
        dist, queue = {target: 0}, deque([target])
        while queue:
            v = queue.popleft()
            for u in incoming[g].get(v, ()):
                if u not in dist:
                    dist[u] = dist[v] + 1
                    queue.append(u)
        distances[iid] = dist
        case = "case1_direct" if rankings[iid][target][0] <= 10 else "case2_forward" if any(n in dist and dist[n] <= 4 for n in order[:10]) else "case3_no_topk_path"
        assert issue["case"] == case, "Case differs from independent directed BFS"
        if case == "case3_no_topk_path":
            assert not any(n in dist and dist[n] <= 4 for n in order[:10]), "Strict Case3 has a reachable Top10 seed"
    canonical_count = 0
    for row in rows(root / "teacher/canonical_paths.parquet"):
        iid = row["issue_id"]
        ns, issue = json.loads(row["nodes_json"]), issues[iid]
        assert issue["canonical_path"] == ns and ns[-1] == targets[iid]
        assert len(ns) == len(set(ns)) and row["hops"] == len(ns) - 1 <= 4
        assert all((u, v) in edges[issue["graph_id"]] for u, v in zip(ns, ns[1:]))
        assert rankings[iid][ns[0]][0] <= 10
        assert distances[iid][ns[0]] == len(ns) - 1, "Canonical path is not shortest for its entry"
        eligible = [n for n in rankings[iid] if n != targets[iid] and rankings[iid][n][0] <= 10 and n in distances[iid] and 1 <= distances[iid][n] <= 4 and
                    (issue["case"] == "case2_forward" or rankings[iid][n][0] < rankings[iid][targets[iid]][0])]
        assert rankings[iid][ns[0]][0] == min(rankings[iid][n][0] for n in eligible)
        canonical_count += 1
    teacher_rows = list(rows(root / "teacher/action_labels.parquet"))
    teachers = {r["state_id"]: r for r in teacher_rows}
    assert len(teachers) == len(teacher_rows), "Duplicate action labels after resume"
    forbidden = {"target", "distance", "case", "teacher", "canonical", "oracle_only", "patch", "pr_url", "is_target", "feasible"}
    state_count, checked_rewards, state_ids = 0, 0, set()
    for name in ("entry_decisions", "next_hop_decisions", "auxiliary_decisions"):
        for row in rows(root / f"derived/{name}.parquet"):
            iid = row["issue_id"]
            assert row["state_id"] not in state_ids, "Duplicate decision state after resume"
            state_ids.add(row["state_id"])
            assert iid in issues and row["state_id"] in teachers, "Orphan decision/teacher"
            o, t = json.loads(row["observation_json"]), teachers[row["state_id"]]
            assert not forbidden & set(o), "Teacher field in policy observation"
            assert all(not forbidden & set(c) for c in o["candidates"])
            g, prefix = o["graph_id"], o["history"]
            assert len(prefix) == len(set(prefix))
            seen, cited = set(o["seen"]), set(o["cited"])
            assert cited == set(prefix) and set(prefix) <= seen
            seeds = sorted(rankings[iid], key=lambda n: rankings[iid][n][0])[:10]
            assert o["seed_pool"] == seeds, "Oracle entry injected into retrieval pool"
            expected_seen = set(seeds) | set(prefix)
            for u in prefix:
                expected_seen.update(outgoing[g].get(u, ()))
            assert seen == expected_seen, "Seen contains unobserved nodes"
            expected = seeds if not prefix else sorted(outgoing[g].get(prefix[-1], set()) - set(prefix)) if o["remaining_hops"] > 0 and o["remaining_inspections"] > 0 else []
            actual = [a["node"] for a in o["candidates"] if a["action"] != "STOP"]
            assert actual == expected, "Incomplete legal candidate set or visited-mask error"
            assert not prefix or any(a["action"] == "STOP" and a["node"] == prefix[-1] for a in o["candidates"])
            labels = json.loads(t["labels_json"])
            assert [(a["action"], a["node"]) for a in o["candidates"]] == [(a["action"], a["node"]) for a in labels]
            d = distances[iid]
            blocked = set(prefix)
            feasible_dist = {}
            if targets[iid] not in blocked:
                feasible_dist[targets[iid]] = 0
                queue = deque([targets[iid]])
                while queue:
                    v = queue.popleft()
                    for u in incoming[g].get(v, ()):
                        if u not in blocked and u not in feasible_dist:
                            feasible_dist[u] = feasible_dist[v] + 1
                            queue.append(u)
            for label in labels:
                v = label["node"]
                if label["action"] == "STOP":
                    assert label["gdcr"] == 0 and label["stop_label"] == int(v == targets[iid])
                    continue
                c = lambda n: 0.0 if n not in d else 2.0 ** -d[n]
                expected_distance = feasible_dist.get(v)
                assert label["feasible_distance"] == expected_distance, "Visited-aware distance mismatch"
                allowed = min(o["remaining_hops"], o["remaining_inspections"] - 1) if not prefix else min(o["remaining_hops"] - 1, o["remaining_inspections"] - 1)
                assert label["feasible"] == (expected_distance is not None and expected_distance <= allowed), "Budget-aware label mismatch"
                new = outgoing[g].get(v, set()) - seen
                assert set(label["new_observations"]) == new
                cite = c(v) if v in seen and v not in cited else 0
                ret = sum(c(n) for n in new)
                assert abs(label["cite"] - cite) < 1e-9 and abs(label["ret_sum"] - ret) < 1e-9
                assert abs(label["gdcr"] - cite - ret) < 1e-9
                checked_rewards += 1
            state_count += 1
    manifest = json.loads((root / "embeddings/manifest.json").read_text(encoding="utf-8"))
    matrices = {name: np.load(root / f"embeddings/{name}.npy", mmap_mode="r") for name in ("issue", "function")}
    for kind, matrix in matrices.items():
        assert matrix.shape == (manifest["counts"].get(kind, 0), manifest["dimension"] or 0)
        for start in range(0, len(matrix), 10000):
            v = matrix[start:start + 10000]
            assert np.isfinite(v).all()
            assert np.allclose(np.linalg.norm(v, axis=1), 1, atol=0.01)
    for row in rows(root / "embeddings/index.parquet"):
        index = row["embedding_index"]
        assert index is None or 0 <= index < len(matrices[row["kind"]])
    similarity_checks = 0
    with (root / "raw/issues.jsonl").open(encoding="utf-8") as stream:
        for issue in map(json.loads, stream):
            q_index = issue["embedding_index"]
            if q_index is None:
                continue
            iid, g = issue["issue_id"], issue["graph_id"]
            available = sorted(function_indices[g], key=lambda n: rankings[iid][n][0])
            if not available:
                continue
            sample = sorted({available[0], available[-1], targets[iid]} |
                            {available[i] for i in np.linspace(0, len(available) - 1, min(10, len(available)), dtype=int)})
            for n in sample:
                if n not in function_indices[g]:
                    continue
                score = float(matrices["function"][function_indices[g][n]] @ matrices["issue"][q_index])
                assert abs(score - rankings[iid][n][1]) < 2e-5, "Cached vector/ranking alignment mismatch"
                similarity_checks += 1
    file_hashes = json.loads((root / "checksums.json").read_text(encoding="utf-8")) if hashes else {}
    if hashes:
        for snapshot in json.loads((root / "raw/snapshot_index.json").read_text(encoding="utf-8")):
            assert file_hashes[snapshot["path"]] == snapshot["sha256"], "Snapshot identity checksum mismatch"
    for name, expected in file_hashes.items():
        p = (root / name).resolve()
        assert root.resolve() in p.parents and p.is_file()
        with p.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        assert actual == expected, "Checksum mismatch: " + name
    result = dict(status="PASS", unique_issues=len(issues), functions=function_count,
        canonical_paths=canonical_count, decision_states=state_count, candidate_rewards_checked=checked_rewards,
        repo_disjoint=True, full_rankings=True, case3_strict_reachability_checked=True,
        teacher_feature_separation=True, checksummed_files=len(file_hashes),
        cached_vector_ranking_pairs_checked=similarity_checks,
        case_counts=dict(Counter(r["case"] for r in catalog)))
    (root / "audit/validation.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=Path(__file__).resolve().parent)
    parser.add_argument("--hashes", action="store_true")
    args = parser.parse_args()
    validate(args.root, args.hashes)
