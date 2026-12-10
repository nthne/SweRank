"""Build a read-only, deduplicated 1--4 hop view of master navigation artifacts."""
import argparse
import csv
import gzip
import hashlib
import json
import shutil
import tempfile
from collections import Counter, defaultdict, deque
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def eligible(path, result, ranks, edges, min_hops=1, max_hops=4):
    nodes = path["nodes"]
    h = path["hops"]
    if not min_hops <= h <= max_hops or len(nodes) != h + 1 or len(set(nodes)) != len(nodes):
        return False
    if any(path.get(k) != result.get(k) for k in ("instance_id", "base_commit", "target", "case")):
        return False
    if nodes[-1] != result["target"] or not path.get("production_path") or path.get("oracle_only"):
        return False
    if not all(n in ranks for n in nodes) or not all((a, b) in edges for a, b in zip(nodes, nodes[1:])):
        return False
    e, t = ranks[nodes[0]], ranks[nodes[-1]]
    if (e, t) != (path.get("entry_rank"), path.get("target_rank")) or t != result["target_rank"]:
        return False
    return 1 <= e <= 10 and ((result["case"] == "case1_direct" and e < t <= 10) or (result["case"] == "case2_forward" and t > 10))


def decision_rows(path, ranking, edges):
    """Use production ranking as node set. Teacher labels are separate from model features."""
    ranks = {n: i + 1 for i, (n, _) in enumerate(ranking)}
    scores = dict(ranking)
    out, inc = defaultdict(set), defaultdict(set)
    for a, b in edges:
        if a in ranks and b in ranks:
            out[a].add(b)
            inc[b].add(a)
    target = path["target"]
    dist, queue = {target: 0}, deque([target])
    while queue:
        u = queue.popleft()
        for v in inc[u]:
            if v not in dist:
                dist[v] = dist[u] + 1
                queue.append(v)
    features, teachers = [], []
    for i, u in enumerate(path["nodes"][:-1]):
        prefix = path["nodes"][:i + 1]
        state = hashlib.sha256(json.dumps([path["instance_id"], prefix]).encode()).hexdigest()
        candidates, labels = [], []
        for v in sorted(out[u] - set(prefix)):
            candidates.append({"function": v, "rank": ranks[v], "similarity": scores[v], "in_degree": len(inc[v]), "out_degree": len(out[v])})
            label = 1 if v in dist and dist[v] == dist.get(u, 0) - 1 else 0 if v not in dist else None
            labels.append({"function": v, "label": label, "teacher_distance": dist.get(v)})
        features.append({"state_id": state, "instance_id": path["instance_id"], "current": u, "prefix": prefix, "candidates": candidates})
        teachers.append({"state_id": state, "label_type": "static_proxy", "candidates": labels})
    informative = sum(any(c["label"] == 1 for c in t["candidates"]) and any(c["label"] == 0 for c in t["candidates"]) for t in teachers)
    return features, teachers, informative


def select(raw, selected, min_hops=1, max_hops=4):
    from build_repository_inventory import scan
    from navigation_resume import validate_result
    raw, selected = Path(raw).resolve(), Path(selected).resolve()
    if not raw.is_dir() or raw == selected or raw in selected.parents or selected in raw.parents:
        raise ValueError("raw and selected must be separate directories")
    if selected.exists():
        raise ValueError("selected must not exist; use a versioned output directory")
    if not 1 <= min_hops <= max_hops <= 4:
        raise ValueError("expected 1 <= min_hops <= max_hops <= 4")
    data = scan(raw)
    errors = list(data["errors"])
    selected.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=selected.name + ".staging-", dir=selected.parent))
    issues, all_paths, canonicals = [], [], []
    checked_archives = {}
    try:
        for rec in data["records"]:
            d, row = rec["issue_dir"], rec["row"]
            if not rec["valid"]:
                # A missing evaluation is backlog. A published invalid result is integrity failure.
                if (d / "result.json").exists():
                    errors.append({"identity": list(rec["identity"]), "error": rec["reason"]})
                continue
            try:
                result = read(d / "result.json")
                ranking = read(d / "ranking.json")
                ranks = {n: i + 1 for i, (n, _) in enumerate(ranking)}
                graph = read(d / "graph.json")
                from et1_single_root_paths import is_source
                prod = {n["id"] for n in graph["nodes"] if is_source(n.get("path", ""))}
                if set(ranks) != prod:
                    raise ValueError("ranking does not cover the full production corpus")
                if result["case"] == "target_missing":
                    # scan() already verified the omitted directory and exact snapshot source.
                    continue
                edges = {(e["source"], e["target"]) for e in graph["edges"]}
                prod_inc = defaultdict(set)
                for source,target in edges:
                    if source in prod and target in prod:prod_inc[target].add(source)
                dist,queue={row["target"]:0},deque([row["target"]])
                while queue:
                    target=queue.popleft()
                    for source in prod_inc[target]:
                        if source not in dist:dist[source]=dist[target]+1;queue.append(source)
                expected_case=("case1_direct" if ranks[row["target"]]<=10 else "case2_forward"
                               if any(n!=row["target"] and ranks[n]<=10 and distance<=4 for n,distance in dist.items())
                               else "case3_no_topk_path")
                if result["case"]!=expected_case:raise ValueError("case disagrees with production graph/ranking")
                candidates, seen_paths = [], set()
                with gzip.open(d / "paths.jsonl.gz", "rt", encoding="utf8") as stream:
                    for line in stream:
                        path = json.loads(line)
                        nodes = tuple(path["nodes"])
                        production=all(n in prod for n in nodes)
                        inference=production and ranks.get(nodes[0],11)<=10
                        if path.get("production_path")!=production or path.get("oracle_only")==inference:
                            raise ValueError("path inference flags disagree with production graph/ranking")
                        if nodes in seen_paths:
                            raise ValueError("duplicate raw path")
                        seen_paths.add(nodes)
                        if eligible(path, result, ranks, edges, min_hops, max_hops) and all(n in prod for n in nodes):
                            candidates.append(path)
                # Verify the claimed enumeration against the graph, including auxiliary paths.
                incoming = defaultdict(set)
                for a, b in edges:
                    incoming[b].add(a)
                from master_navigation_v2 import simple_paths
                expected = simple_paths(row["target"], incoming, rec["config"]["raw_depth"])
                for nodes in expected:
                    if tuple(nodes) not in seen_paths:
                        raise ValueError("incomplete raw path enumeration")
                    seen_paths.remove(tuple(nodes))
                if seen_paths:
                    raise ValueError("raw paths exceed configured depth")
                if not candidates:
                    continue
                candidates.sort(key=lambda p: (p["entry_rank"], p["hops"], p["nodes"], p["path_id"]))
                canonical = candidates[0]
                features, teachers, informative = decision_rows(canonical, ranking, edges)
                dest = stage / d.relative_to(raw)
                shutil.copytree(d, dest)
                snap = read(d / "snapshot.json")
                archive = rec["repo_dir"] / "snapshots" / snap["file"]
                archive_dest = stage / archive.relative_to(raw)
                archive_dest.parent.mkdir(parents=True, exist_ok=True)
                if not archive_dest.exists():
                    shutil.copy2(archive, archive_dest)
                valid, reason = validate_result(dest, rec["config"]["embedding_max_tokens"], archive_dest.parent)
                if not valid:
                    raise ValueError("copied result validation: " + reason)
                shutil.copy2(rec["repo_dir"] / "repository.json", stage / rec["repo_dir"].relative_to(raw) / "repository.json")
                for name in ("config.json", "exclusions.json"):
                    target = stage / rec["shard"].relative_to(raw) / name
                    if not target.exists():
                        shutil.copy2(rec["shard"] / name, target)
                write(dest / "selection.json", {"canonical": canonical, "eligible_path_count": len(candidates),
                      "informative_states": informative, "provenance": rec["provenance"]})
                write(dest / "selected_decision_features.json", features)
                write(dest / "selected_teacher_labels.json", teachers)
                write(dest / "selected_paths.json", candidates)
                for file in dest.iterdir():
                    if file.is_file():
                        checked_archives[str(file.relative_to(stage))] = hashlib.sha256(file.read_bytes()).hexdigest()
                if str(archive_dest.relative_to(stage)) not in checked_archives:
                    checked_archives[str(archive_dest.relative_to(stage))] = snap["sha256"]
                all_paths.extend(candidates)
                canonicals.append(canonical)
                issues.append({"repo": row["repo"], "repo_id": row["repo_id"], "issue_number": row["issue_number"],
                               "issue_url": row["issue_url"], "instance_id": row["instance_id"], "case": result["case"],
                               "entry_rank": canonical["entry_rank"], "target_rank": canonical["target_rank"],
                               "hops": canonical["hops"], "eligible_paths": len(candidates), "informative_states": informative,
                               "path": json.dumps(canonical["nodes"]), "function_links": json.dumps(canonical["function_links"]),
                               "artifact_path": str(d.relative_to(raw))})
            except (OSError, ValueError, KeyError, TypeError, EOFError) as exc:
                errors.append({"identity": list(rec["identity"]), "error": str(exc)})
        # Publish only a complete, internally consistent selected view.
        if errors:
            error_file = selected.with_name(selected.name + ".selection_errors.json")
            write(error_file, errors)
            raise ValueError(f"selection rejected {len(errors)} integrity errors; see {error_file}")
        for name, paths in (("selected_paths", all_paths), ("canonical_paths", canonicals)):
            (stage / (name + ".jsonl")).write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in paths), encoding="utf8")
        fields = ["repo", "repo_id", "issue_number", "issue_url", "instance_id", "case", "entry_rank", "target_rank", "hops",
                  "eligible_paths", "informative_states", "path", "function_links", "artifact_path"]
        with (stage / "selected_issues.csv").open("w", encoding="utf8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields); w.writeheader(); w.writerows(issues)
        summary = {"goal": 1000, "evaluated_unique_issues": sum(r["valid"] for r in data["records"]),
                   "selected_unique_issues": len(issues), "selected_paths": len(all_paths),
                   "case_distribution": dict(Counter(r["case"] for r in issues)),
                   "canonical_hop_distribution": dict(Counter(p["hops"] for p in canonicals)),
                   "all_selected_path_hop_distribution": dict(Counter(p["hops"] for p in all_paths)),
                   "informative_training_issues": sum(r["informative_states"] > 0 for r in issues),
                   "shortfall": max(0, 1000 - len(issues)), "integrity_errors": 0,
                   "min_hops": min_hops, "max_hops": max_hops}
        write(stage / "summary.json", summary)
        write(stage / "selection_errors.json", [])
        write(stage / "checksums.json", checked_archives)
        stage.rename(selected)
        return summary
    finally:
        if stage.exists():
            if stage.resolve().parent != selected.parent:
                raise ValueError("refusing to remove staging directory outside selected parent")
            shutil.rmtree(stage)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--raw", required=True); p.add_argument("--selected", required=True)
    p.add_argument("--min-hops", type=int, default=1); p.add_argument("--max-hops", type=int, default=4)
    a = p.parse_args()
    print(json.dumps(select(a.raw, a.selected, a.min_hops, a.max_hops), indent=2))


if __name__ == "__main__":
    main()
