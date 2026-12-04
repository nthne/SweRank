"""Build a read-only, deduplicated 1--4 hop view of master navigation artifacts."""
import argparse
import csv
import gzip
import hashlib
import json
import shutil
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
    raw, selected = Path(raw).resolve(), Path(selected).resolve()
    if not raw.is_dir() or raw == selected or raw in selected.parents or selected in raw.parents:
        raise ValueError("raw and selected must be separate directories")
    if selected.exists() and any(selected.iterdir()):
        raise ValueError("selected must be empty; use a new output directory")
    if not 1 <= min_hops <= max_hops <= 4:
        raise ValueError("expected 1 <= min_hops <= max_hops <= 4")
    selected.mkdir(parents=True, exist_ok=True)
    evaluated, chosen, issues, rejected = set(), set(), [], []
    case_counts, hop_counts, path_hops, case_hops = Counter(), Counter(), Counter(), Counter()
    checked_snapshots = set()
    excluded = set()
    manifests = list(raw.rglob("exclusions.json"))
    if not manifests:
        raise ValueError("missing benchmark exclusion manifest")
    for p in manifests:
        m = read(p)
        if m.get("policy") != "fail_closed_repository_level_exclusion" or not m.get("excluded_repos"):
            raise ValueError("invalid benchmark exclusion manifest")
        excluded.update(m["excluded_repos"])
    with (selected / "selected_paths.jsonl").open("w", encoding="utf-8") as paths, (selected / "canonical_paths.jsonl").open("w", encoding="utf-8") as canonical_out:
        for result_file in sorted(raw.rglob("result.json")):
            result = read(result_file)
            identity = (result["repo_id"], result["issue_number"])
            evaluated.add(identity)
            if result["repo"].lower() in excluded:
                raise ValueError("benchmark repository in raw data: " + result["repo"])
            if identity in chosen or not result.get("enumeration_complete") or result["case"] not in ("case1_direct", "case2_forward"):
                continue
            d = result_file.parent
            try:
                ranking = read(d / "ranking.json")
                ranks = {n: i + 1 for i, (n, _) in enumerate(ranking)}
                edges = {(e["source"], e["target"]) for e in read(d / "graph.json")["edges"]}
                candidates = {}
                with gzip.open(d / "paths.jsonl.gz", "rt", encoding="utf-8") as f:
                    for line in f:
                        p = json.loads(line)
                        if eligible(p, result, ranks, edges, min_hops, max_hops):
                            candidates[p["path_id"]] = p
                if not candidates:
                    continue
                paths_for_issue = sorted(candidates.values(), key=lambda p: (p["entry_rank"], p["hops"], p["nodes"], p["path_id"]))
                canonical = paths_for_issue[0]
                snap = read(d / "snapshot.json")
                repo_dir = d.parent.parent
                archive = repo_dir / "snapshots" / snap["file"]
                if archive not in checked_snapshots:
                    with archive.open("rb") as f:
                        if hashlib.file_digest(f, "sha256").hexdigest() != snap["sha256"]:
                            raise ValueError("snapshot checksum mismatch")
                    checked_snapshots.add(archive)
                if snap["commit"] != result["base_commit"]:
                    raise ValueError("snapshot commit mismatch")
                features, teachers, informative = decision_rows(canonical, ranking, edges)
                dest = selected / d.relative_to(raw)
                shutil.copytree(d, dest)
                archive_dest = selected / archive.relative_to(raw)
                archive_dest.parent.mkdir(parents=True, exist_ok=True)
                if not archive_dest.exists():
                    shutil.copy2(archive, archive_dest)
                if (repo_dir / "repository.json").exists():
                    shutil.copy2(repo_dir / "repository.json", selected / repo_dir.relative_to(raw) / "repository.json")
                # Original result and labels stay unchanged; new labels are explicitly namespaced.
                write(dest / "selection.json", {"canonical": canonical, "eligible_path_count": len(paths_for_issue), "informative_states": informative})
                write(dest / "selected_decision_features.json", features)
                write(dest / "selected_teacher_labels.json", teachers)
                for p in paths_for_issue:
                    paths.write(json.dumps(p, ensure_ascii=False) + "\n")
                    path_hops[p["hops"]] += 1
                canonical_out.write(json.dumps(canonical, ensure_ascii=False) + "\n")
                chosen.add(identity)
                case_counts[result["case"]] += 1
                hop_counts[canonical["hops"]] += 1
                case_hops[f'{result["case"]}:{canonical["hops"]}'] += 1
                issues.append({"repo": result["repo"], "repo_id": result["repo_id"], "issue_number": result["issue_number"], "issue_url": result["issue_url"], "case": result["case"], "entry_rank": canonical["entry_rank"], "target_rank": canonical["target_rank"], "hops": canonical["hops"], "eligible_paths": len(paths_for_issue), "informative_states": informative, "path": json.dumps(canonical["nodes"]), "function_links": json.dumps(canonical["function_links"]), "artifact_path": str(dest.relative_to(selected))})
            except (OSError, ValueError, KeyError, TypeError) as exc:
                rejected.append({"identity": list(identity), "error": str(exc)})
    fields = ["repo", "repo_id", "issue_number", "issue_url", "case", "entry_rank", "target_rank", "hops", "eligible_paths", "informative_states", "path", "function_links", "artifact_path"]
    with (selected / "selected_issues.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(issues)
    summary = {"goal": 1000, "evaluated_unique_issues": len(evaluated), "selected_unique_issues": len(chosen), "selected_paths": sum(path_hops.values()), "case_distribution": dict(case_counts), "canonical_hop_distribution": dict(hop_counts), "case_hop_distribution": dict(case_hops), "all_selected_path_hop_distribution": dict(path_hops), "informative_training_issues": sum(r["informative_states"] > 0 for r in issues), "shortfall": max(0, 1000 - len(chosen)), "integrity_errors": len(rejected), "min_hops": min_hops, "max_hops": max_hops}
    write(selected / "summary.json", summary)
    write(selected / "selection_errors.json", rejected)
    write(selected / "exclusions.json", {"policy": "fail_closed_repository_level_exclusion", "excluded_repos": sorted(excluded)})
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--raw", required=True)
    p.add_argument("--selected", required=True)
    p.add_argument("--min-hops", type=int, default=1)
    p.add_argument("--max-hops", type=int, default=4)
    a = p.parse_args()
    print(json.dumps(select(a.raw, a.selected, a.min_hops, a.max_hops), indent=2))
