"""Audited terminal quarantine for a full source corpus above the frozen 15,000 limit."""
import hashlib
import json
import re
from pathlib import Path
from datetime import datetime, timezone

SCHEMA = "navigation-corpus-quarantine-v1"
LIMIT = 15000


def read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def row_sha(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def evidence(directory, limit=LIMIT, snapshot_cache=None):
    from et1_single_root_paths import is_source
    directory = Path(directory)
    if limit != LIMIT or (directory/"result.json").exists():
        raise ValueError("quarantine requires the frozen limit and no published evaluation")
    row, graph, snap = (read(directory/name) for name in ("issue.json", "graph.json", "snapshot.json"))
    ids = [n["id"] for n in graph["nodes"]]
    if directory.name != row["instance_id"] or len(ids) != len(set(ids)):
        raise ValueError("quarantine identity or graph conflict")
    count = sum(is_source(n["path"]) for n in graph["nodes"])
    if count <= LIMIT:
        raise ValueError("quarantine corpus does not exceed 15000")
    if Path(snap["file"]).name != snap["file"] or snap["commit"] != row["base_commit"]:
        raise ValueError("quarantine snapshot identity mismatch")
    archive = directory.parent.parent/"snapshots"/snap["file"]
    stat = archive.stat(); key = (str(archive.resolve()), stat.st_size, stat.st_mtime_ns)
    checksum = snapshot_cache.get(key) if snapshot_cache is not None else None
    if checksum is None:
        checksum = sha(archive)
        if snapshot_cache is not None:
            snapshot_cache[key] = checksum
    if checksum != snap["sha256"] or stat.st_size != snap["bytes"]:
        raise ValueError("quarantine snapshot checksum mismatch")
    graph_code = Path(__file__).with_name("typed_call_graph.py").read_bytes().replace(b"\r\n", b"\n")
    return {"schema": SCHEMA, "reason": "corpus_too_large", "max_functions": LIMIT,
            "policy": "oversized-corpus-audited-15000-v1",
            "source_functions": count, "row_sha256": row_sha(row),
            **{k: row[k] for k in ("instance_id", "repo", "repo_id", "issue_number", "base_commit", "target")},
            "graph_sha256": sha(directory/"graph.json"),
            "graph_implementation_sha256": hashlib.sha256(graph_code).hexdigest(),
            "snapshot_sha256": checksum, "snapshot_bytes": stat.st_size,
            "raw_preserved": True, "evaluated": False, "selected": False}


def validate_quarantine(directory, limit=LIMIT, snapshot_cache=None):
    try:
        saved = read(Path(directory)/"quarantine.json")
        expected = evidence(directory, limit, snapshot_cache)
        if any(saved.get(k) != value for k, value in expected.items()):
            raise ValueError("quarantine receipt differs from frozen evidence")
        if saved.get("prior_error") is not None:
            if read(Path(directory)/"error.json") != saved["prior_error"]:
                raise ValueError("quarantine original error differs from audit")
        return True, saved
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return False, str(exc)


def maybe_quarantine(directory, limit=LIMIT):
    """Reuse intact saved graph/snapshot evidence; never quarantine a mere error string."""
    directory = Path(directory)
    if (directory/"quarantine.json").exists():
        valid, value = validate_quarantine(directory, limit)
        if not valid:
            raise ValueError("invalid quarantine: "+value)
        return value
    if not all((directory/name).exists() for name in ("issue.json", "graph.json", "snapshot.json")):
        return None
    if (directory/"result.json").exists():
        return None
    from et1_single_root_paths import is_source
    if sum(is_source(n["path"]) for n in read(directory/"graph.json")["nodes"]) <= limit:
        return None
    receipt = evidence(directory, limit)
    receipt["created_at"] = datetime.now(timezone.utc).isoformat()
    if (directory/"error.json").exists():
        receipt["prior_error"] = read(directory/"error.json")
    temporary = directory/"quarantine.json.tmp"
    temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf8")
    temporary.replace(directory/"quarantine.json")
    return receipt


def compact_quarantine_valid(record, protocol):
    """Verify the publisher's audit binding when only the checksummed compact index is present."""
    q = record.get("quarantine")
    if not isinstance(q, dict):
        return False
    fields = ("instance_id", "repo", "repo_id", "issue_number", "base_commit", "target")
    return (q.get("schema") == SCHEMA and q.get("reason") == "corpus_too_large"
            and q.get("policy") == "oversized-corpus-audited-15000-v1"
            and q.get("max_functions") == protocol.get("max_functions") == LIMIT
            and type(q.get("source_functions")) is int and q["source_functions"] > LIMIT
            and q.get("graph_implementation_sha256") == protocol.get("graph_sha256")
            and q.get("row_sha256") == record.get("row_sha256") == row_sha(record["row"])
            and all(q.get(k) == record["row"].get(k) for k in fields)
            and all(isinstance(q.get(k), str) and len(q[k]) == 64
                    and all(c in "0123456789abcdef" for c in q[k]) for k in ("graph_sha256", "snapshot_sha256"))
            and type(q.get("snapshot_bytes")) is int and q["snapshot_bytes"] > 0
            and q.get("raw_preserved") is True and q.get("evaluated") is False and q.get("selected") is False
            and record.get("valid") is False and not record.get("selection") and not record.get("result"))


def raw_location(record):
    """Quarantined evidence lives in raw checkpoints, outside selected materialization."""
    artifact=record.get("raw_artifact")
    if artifact is None:
        # Compatibility with the first audited report, whose generic record pointer names selected.
        match=re.fullmatch(r"master-(?:selected|shard)-(\d+)",record["artifact"])
        if not match:
            raise ValueError("quarantine raw artifact locator is missing")
        artifact="master-shard-"+match[1]
    if not re.fullmatch(r"master-shard-\d+",artifact):
        raise ValueError("invalid quarantine raw artifact locator")
    relative=record["artifact_path"].replace("\\","/")
    from pathlib import PurePosixPath
    parts=PurePosixPath(relative).parts
    if (PurePosixPath(relative).is_absolute() or ".." in parts or ":" in relative
            or len(parts)!=4 or parts[0]!="repos" or parts[2]!="issues"
            or (record.get("row") and parts[-1]!=record["row"]["instance_id"])):
        raise ValueError("invalid quarantine raw path")
    return {"artifact":artifact,"artifact_run_id":record.get("run_id"),"artifact_path":relative,
            "receipt_path":relative+"/quarantine.json"}
