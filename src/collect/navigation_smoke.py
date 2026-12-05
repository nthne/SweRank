"""Replay one small frozen issue in isolation and compare with the preserved evaluation."""
import argparse
import shutil
import sys
from pathlib import Path
from navigation_resume import read, write, validate_result
from run_navigation_chunk import run


def replay(root, output, seconds):
    import numpy as np
    root, output = Path(root), Path(output)
    config = read(root / "config.json")
    results = [p.parent for p in root.glob("repos/*/issues/*/result.json")
               if validate_result(p.parent, config["embedding_max_tokens"])[0]]
    if not results:
        raise ValueError("No validated frozen issue available for replay")
    chosen = min(results, key=lambda d: (read(d / "result.json")["nodes"], d.name))
    baseline, row = read(chosen / "result.json"), read(chosen / "issue.json")
    repo = chosen.parent.parent
    dest = output / "repos" / repo.name
    dest.mkdir(parents=True, exist_ok=True)
    write(dest / "collection.json", {"rows":[row], "report":{"repo":row["repo"], "status":"isolated_replay"}})
    snap = read(chosen / "snapshot.json")
    archive = dest / "snapshots" / snap["file"]
    archive.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(repo / "snapshots" / snap["file"], archive)
    write(dest / "issues" / chosen.name / "snapshot.json", snap)
    write(output / "exclusions.json", read(root / "exclusions.json"))
    command = [sys.executable, str(Path(__file__).with_name("master_navigation_v2.py")),
               "--repos-file", config["repos_file"], "--exclusions", str(output / "exclusions.json"),
               "--output", str(output), "--model-revision", config["model_revision"],
               "--replay-instance", row["instance_id"], "--max-new-issues", "1"]
    for field in ("shard_index", "shard_count", "max_prs", "max_issues_per_repo", "pr_pages", "min_stars",
                  "max_size_kb", "max_functions", "raw_depth", "path_safety_limit", "embedding_max_tokens"):
        command.extend(["--" + field.replace("_", "-"), str(config[field])])
    print("SMOKE REPLAY", row["repo"], row["issue_number"], "nodes", baseline["nodes"], flush=True)
    run(command, output, seconds)
    fresh = dest / "issues" / chosen.name
    valid, reason = validate_result(fresh, config["embedding_max_tokens"])
    if not valid:
        raise ValueError("Replay did not complete: " + reason)
    result = read(fresh / "result.json")
    for field in ("nodes", "edges", "raw_paths", "hop_counts", "case", "target_rank", "enumeration_complete"):
        if result[field] != baseline[field]:
            raise ValueError("Replay differs from frozen result: " + field)
    old_ranking, new_ranking = dict(read(chosen / "ranking.json")), dict(read(fresh / "ranking.json"))
    if old_ranking.keys() != new_ranking.keys():
        raise ValueError("Replay ranking corpus differs")
    delta = max(abs(old_ranking[n]-new_ranking[n]) for n in old_ranking)
    if not np.allclose(list(old_ranking.values()), [new_ranking[n] for n in old_ranking], atol=1e-5, rtol=1e-5):
        raise ValueError("Replay ranking scores differ")
    write(root / "smoke_validation.json", {"status":"passed", "instance_id":row["instance_id"],
          "repo":row["repo"], "issue_number":row["issue_number"], "nodes":result["nodes"],
          "raw_paths":result["raw_paths"], "target_rank":result["target_rank"], "max_score_difference":delta,
          "validation":"isolated full replay; preserved dataset results unchanged"})
    print("SMOKE REPLAY PASSED", row["repo"], row["issue_number"], "max score delta", delta, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--root", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--seconds", type=int, default=1200)
    a = p.parse_args()
    replay(a.root, a.output, a.seconds)
