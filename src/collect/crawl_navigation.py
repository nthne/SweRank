"""One entry point for inventory, frozen backlog, selection, discovery, crawl and reporting."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from navigation_resume import read
from local_env import load_local_env


def main(argv=None):
    load_local_env()
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    for command, module in (("inventory", "build_repository_inventory"), ("select", "select_navigation_dataset"),
                            ("discover", "discover_navigation_batch"),
                            ("screen", "screen_navigation_repositories"),
                            ("rank-screened", "rank_repository_candidates"),
                            ("prepare-screened", "prepare_screened_pilot"),
                            ("prepare-screened-expansion", "prepare_screened_expansion"),
                            ("evaluate-screened", "evaluate_screened_pilot")):
        parser = sub.add_parser(command, add_help=False)
        parser.set_defaults(module=module)
    report = sub.add_parser("report")
    report.add_argument("--raw", required=True); report.add_argument("--selected")
    report.add_argument("--output", required=True); report.add_argument("--expected-shards", type=int, default=20)
    backlog = sub.add_parser("backlog")
    backlog.add_argument("--raw", required=True); backlog.add_argument("--pending")
    backlog.add_argument("--max-new-issues", type=int, default=0)
    crawl = sub.add_parser("crawl")
    crawl.add_argument("--candidates", required=True); crawl.add_argument("--exclusions", required=True)
    crawl.add_argument("--output", required=True); crawl.add_argument("--model-revision", required=True)
    crawl.add_argument("--max-issues-per-repo", type=int, default=10)
    crawl.add_argument("--shard-index", type=int, default=0); crawl.add_argument("--shard-count", type=int, default=20)
    crawl.add_argument("--baseline-report", help="Stop before starting another bounded expansion when the global goal is reached")
    a, rest = p.parse_known_args(argv)
    if hasattr(a, "module"):
        return subprocess.call([sys.executable, str(Path(__file__).with_name(a.module + ".py")), *rest])
    if a.command == "crawl":
        if not os.getenv("GITHUB_TOKEN"):
            p.error("Set GITHUB_TOKEN in the repository .env or terminal environment before crawling")
        if a.max_issues_per_repo==10:
            from navigation_exclusions import require_resolved
            require_resolved(read(a.exclusions))
        if a.baseline_report and read(Path(a.baseline_report)/"summary.json").get("goal_reached"):
            print("Selected goal reached; no new crawl started")
            return 0
        args = ["--repos-file", a.candidates, "--exclusions", a.exclusions, "--output", a.output,
                "--model-revision", a.model_revision, "--max-issues-per-repo", str(a.max_issues_per_repo),
                "--shard-index", str(a.shard_index), "--shard-count", str(a.shard_count)]
        return subprocess.call([sys.executable, str(Path(__file__).with_name("master_navigation_v2.py")), *args, *rest])
    if rest:p.error("unrecognized arguments: " + " ".join(rest))
    if a.command == "backlog":
        from build_repository_inventory import load_protocol,scan,pending_record
        from master_navigation_v2 import run_backlog
        from navigation_progress import Progress
        import master_navigation_v2 as collector
        roots, configs, _ = load_protocol(a.raw)
        data=scan(a.raw)
        if data["errors"]:raise ValueError("inventory integrity errors")
        if a.pending:
            frozen=[json.loads(line) for line in Path(a.pending).read_text(encoding="utf8").splitlines() if line.strip()]
        else:
            frozen=[pending_record(r,data["raw"]) for r in data["records"] if not r["valid"]]
        current={tuple(map(str,r["identity"])):r for r in data["records"]}
        by_shard={root:[] for root in roots}
        for record in frozen:
            ident=tuple(map(str,record["identity"]))
            if ident not in current or current[ident]["row"]!=record["row"]:
                raise ValueError("pending manifest frozen input mismatch or missing identity")
            by_shard[current[ident]["shard"]].append(record)
        failed = False
        for root, config in zip(roots, configs):
            collector._progress = Progress(root, config["shard_index"])
            result = run_backlog(root, SimpleNamespace(**{**config, "max_new_issues": a.max_new_issues}), by_shard[root])
            print(json.dumps(result, indent=2))
            failed |= result["status"] == "FAILED"
        final=scan(a.raw)
        remaining=sum(not r["valid"] for r in final["records"])
        print(json.dumps({"scope":"global_canonical_backlog","remaining":remaining,
                          "status":"FAILED" if failed else "PARTIAL" if remaining else "BACKLOG_COMPLETE"}))
        return int(failed)
    from master_navigation_report import summarize
    result = summarize(Path(a.raw), Path(a.output), a.expected_shards, Path(a.selected) if a.selected else None)
    return 1 if result["status"] == "FAILED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
