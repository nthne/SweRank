import gzip
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from build_benchmark_exclusions import BENCHMARKS
from navigation_resume import write
from master_navigation_v2 import analyze, MODEL


def manifest():
    return {"policy": "fail_closed_repository_level_exclusion", "excluded_repos": ["bench/repo"],
            "sources": [{"dataset": b, "revision": "pinned", "rows": 1, "repositories": 1} for b in BENCHMARKS],
            "excluded_repo_ids": [999], "identities_resolved": True,
            "repository_identities":[{"id":999,"full_name":"bench/repo","aliases":[]}]}


def shard(root, index=0, count=1):
    root = Path(root)
    config = dict(schema="master-v2", model=MODEL, model_revision="revision", embedding_max_tokens=2048,
                  raw_depth=8, shard_count=count, shard_index=index, max_prs=200, max_issues_per_repo=100,
                  pr_pages=20, min_stars=100, max_size_kb=150000, max_functions=15000, path_safety_limit=0)
    write(root / "config.json", config); write(root / "exclusions.json", manifest())
    return root


def issue(root, number=1, instance=None, merged="2020-01-01", repo_id=1, rank=3):
    rd = root / "repos" / "owner__repo"
    write(rd / "repository.json", {"id": repo_id, "full_name": "owner/repo"})
    instance = instance or str(number)
    row = dict(instance_id=instance, repo="owner/repo", repo_id=repo_id, issue_number=number,
               pr_number=int(instance) if instance.isdigit() else number, pr_merged_at=merged,
               base_commit="abc", target="T", query="full query", issue_url="issue", pr_url="pr", temporal_risk=True)
    d = rd / "issues" / instance
    write(d / "issue.json", row)
    names = ["A", "N", "T"] + [f"X{i}" for i in range(12)]
    symbols = {n: SimpleNamespace(path="src/a.py", start_line=1, end_line=2) for n in names}
    names.remove("T"); names.insert(rank - 1, "T")
    ranking = [[n, 1 - i / 100] for i, n in enumerate(names)]
    edges = [{"source": "A", "target": n} for n in ("N", "T")]
    paths = []
    result = analyze("T", symbols, edges, ranking, emit=paths.append, instance_id=instance, repo="owner/repo", sha="abc")
    write(d / "result.json", {**row, **result, "model_max_tokens": 2048})
    write(d / "ranking.json", ranking); write(d / "file_ranking.json", [["src/a.py", 1]])
    write(d / "graph.json", {"nodes": [{"id": n, "path": "src/a.py"} for n in names], "edges": edges})
    with gzip.open(d / "paths.jsonl.gz", "wt", encoding="utf8") as f:
        f.writelines(json.dumps(p) + "\n" for p in paths)
    archive = rd / "snapshots/abc.tar.gz"
    archive.parent.mkdir(exist_ok=True); archive.write_bytes(b"snapshot")
    write(d / "snapshot.json", {"file": archive.name, "commit": "abc", "bytes": 8,
                               "sha256": hashlib.sha256(b"snapshot").hexdigest()})
    return row, d


def partial(root, rows):
    write(root / "repos/owner__repo/collection_progress.json", {"repo": "owner/repo", "rows": rows,
          "prs_inspected": 2, "processed_prs": [7, 8], "rejections": {}})
