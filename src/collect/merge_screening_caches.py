"""Supplement scoped screening caches while requiring monotonic frozen evidence."""
import argparse
import json
from pathlib import Path
import shutil
from navigation_resume import read
from screening_common import sha, recover_audit


def shards(root):
    found = {}
    for config in Path(root).rglob("screening_config.json"):
        value = read(config); shard = value["shard_index"]
        if shard in found:
            raise ValueError("duplicate screening shard")
        if not (config.parent/"input_provenance.json").exists():
            raise ValueError("missing screening input contract")
        found[shard] = config.parent
    return found


def verify_monotonic(fresh, previous):
    if read(fresh/"input_provenance.json") != read(previous/"input_provenance.json"):
        raise ValueError("screening checkpoint input mismatch")
    for old in previous.glob("repos/*"):
        new = fresh/"repos"/old.name
        if not new.exists():
            raise ValueError("lost repository checkpoint")
        old_state, _ = recover_audit(old)
        new_state, _ = recover_audit(new)
        after = {r["instance_id"]: r for r in new_state.get("rows", [])}
        if any(after.get(row["instance_id"]) != row for row in old_state.get("rows", [])):
            raise ValueError("lost or changed a frozen accepted row")
        if not set(old_state.get("processed_prs", [])) <= set(new_state.get("processed_prs", [])):
            raise ValueError("lost processed PR checkpoint")
        for folder in ("pr_pages", "source_cache", "api_cache"):
            for path in (old/folder).glob("*.json"):
                target = new/folder/path.name
                if not target.exists() or sha(path) != sha(target):
                    raise ValueError("changed immutable screening cache: "+folder)


def merge(current, previous, output):
    current, previous, output = Path(current), Path(previous), Path(output)
    if output.exists():
        raise ValueError("merged cache output must not exist")
    fresh, prior = shards(current), shards(previous)
    if not fresh and not prior:
        raise ValueError("no screening caches")
    output.mkdir(parents=True)
    for index in sorted(fresh.keys() | prior.keys()):
        if index in fresh and index in prior:
            verify_monotonic(fresh[index], prior[index])
        source = fresh.get(index, prior.get(index))
        shutil.copytree(source, output/f"screening-cache-{index}")
    return sorted(fresh.keys() | prior.keys())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--current", required=True); p.add_argument("--previous", required=True); p.add_argument("--output", required=True)
    a = p.parse_args(); print(json.dumps(merge(a.current, a.previous, a.output)))
