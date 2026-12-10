"""Print the progress of an already-running local crawl without restarting it."""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path


def show(raw):
    path = Path(raw) / "progress.json"
    try:
        state = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError) as exc:
        print(f"Waiting for {path}: {exc}", flush=True)
        return
    fields = [f"stage={state.get('stage', 'unknown')}"]
    if state.get("repo_index") is not None:
        fields.append(f"repo={state['repo_index']}/{state.get('repos_assigned', '?')}")
    if state.get("repo"):
        fields.append(state["repo"])
    if state.get("issue_number") is not None:
        fields.append(f"issue=#{state['issue_number']}")
    if state.get("stage") == "collect_prs":
        fields.append(f"prs={state.get('prs_inspected_repo', 0)}")
        fields.append(f"accepted={state.get('accepted_rows_repo', 0)}")
    embedding = state.get("embedding")
    if state.get("stage") == "embedding" and embedding:
        fields.append(f"embedding={embedding['new_completed']}/{embedding['new_total']}")
        fields.append(f"cached={embedding['cache_hits']}")
    if state.get("error"):
        fields.append(f"error={state['error']}")
    current = datetime.now(timezone.utc)
    if state.get("updated_at"):
        updated = datetime.fromisoformat(state["updated_at"])
        fields.append(f"last_update={max(0, int((current - updated).total_seconds()))}s ago")
    print(f"[{current.astimezone().strftime('%H:%M:%S')}] " + " | ".join(fields), flush=True)


def main():
    default = Path(__file__).resolve().parents[2] / "outputs/navigation-local-20261210/raw/master-shard-0"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=default)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.interval <= 0:
        parser.error("--interval must be positive")
    try:
        while True:
            show(args.raw)
            if args.once:
                return
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
