"""Verify unverified graphs against frozen src/collect/typed_call_graph.py (V2 full source).

Runs collect_repo_v2(root, max_source_chars=10**9) in parallel temp directories and compares
exact (node_id, len(source_code)), (source, target, edge_type), and parse_errors against
the assembled Parquet tables. Exact matches have exact_graph_extractor_unverified cleared
without mutating rankings, embeddings, cases, or canonical paths.
"""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
import hashlib
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import time
import warnings

import pyarrow.parquet as pq

SWERANK_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SHA = "2c80937e2cb6bef3629498a63b0433c75e009112088eec716b7eec46d0030424"
EXPECTED_PROTOCOL = "typed-v2-full-source-v1"


def read_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def write_json(p, value):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def extract_one(args):
    gid, snap_path_str = args
    warnings.filterwarnings("ignore", category=SyntaxWarning)
    sys.path.insert(0, str(SWERANK_ROOT / "src/collect"))
    from typed_call_graph import collect_repo_v2

    t0 = time.time()
    try:
        with tempfile.TemporaryDirectory() as td:
            with tarfile.open(snap_path_str, "r:gz") as tf:
                try:
                    tf.extractall(td, filter="data")
                except TypeError:
                    tf.extractall(td)
            subdirs = [p for p in Path(td).iterdir() if p.is_dir()]
            repo_root = subdirs[0] if len(subdirs) == 1 else Path(td)
            symbols, edges, stats = collect_repo_v2(repo_root, max_source_chars=10**9)
        dt = time.time() - t0
        nodes = {k: len(getattr(v, "source", "") or "") for k, v in symbols.items()}
        edge_set = {(e["source"], e["target"], e["type"]) for e in edges}
        return gid, True, nodes, edge_set, int(stats.get("parse_errors", 0)), dt, None
    except Exception as exc:
        return gid, False, None, None, None, time.time() - t0, f"{type(exc).__name__}: {exc}"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="Path to final_data")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--state-dir", type=Path, default=SWERANK_ROOT / "outputs/graph-extractor-verify")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()

    extractor_path = SWERANK_ROOT / "src/collect/typed_call_graph.py"
    actual_sha = hashlib.sha256(extractor_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if actual_sha != EXPECTED_SHA:
        raise RuntimeError(f"Extractor SHA mismatch: expected {EXPECTED_SHA}, got {actual_sha}")

    root = args.root.resolve()
    args.state_dir.mkdir(parents=True, exist_ok=True)
    res_file = args.state_dir / "results.json"
    results = read_json(res_file) if res_file.exists() else {}

    catalog = read_json(root / "audit/catalog.json")
    eg = [r for r in catalog if "exact_graph_extractor_unverified" in r["blockers"]]
    graph_to_snap = {}
    for r in eg:
        if r.get("snapshot_status") != "checksum_verified" or not r.get("snapshot_ref"):
            raise RuntimeError(f"Missing snapshot for {r['issue_id']}")
        graph_to_snap[r["graph_id"]] = str(root / r["snapshot_ref"])

    todo = [(gid, sp) for gid, sp in sorted(graph_to_snap.items()) if gid not in results]
    print(f"Verified extractor SHA={actual_sha[:16]}...; graphs={len(graph_to_snap)}, cached={len(results)}, todo={len(todo)}, workers={args.workers}", flush=True)

    rg_idx = read_json(root / "raw/row_group_index.json")
    fn_pf = pq.ParquetFile(root / "raw/functions.parquet")
    ed_pf = pq.ParquetFile(root / "raw/graph_edges.parquet")
    gd = {r["graph_id"]: r for r in pq.read_table(root / "raw/graph_diagnostics.parquet").to_pylist()}

    def load_stored(gid):
        fn_rows = fn_pf.read_row_groups(rg_idx["raw/functions.parquet"][gid], columns=["graph_id", "node_id", "source_code"]).to_pylist()
        stored_nodes = {r["node_id"]: len(r["source_code"]) for r in fn_rows if r["graph_id"] == gid}
        ed_rows = ed_pf.read_row_groups(rg_idx["raw/graph_edges.parquet"][gid], columns=["graph_id", "source", "target", "edge_type"]).to_pylist()
        stored_edges = {(r["source"], r["target"], r["edge_type"]) for r in ed_rows if r["graph_id"] == gid}
        stored_pe = int(gd[gid]["parse_error_count"] or 0)
        return stored_nodes, stored_edges, stored_pe

    if todo:
        t0 = time.time()
        done = 0
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(extract_one, item) for item in todo]
            for fut in as_completed(futs):
                gid, ok, new_nodes, new_edges, new_pe, dt, err = fut.result()
                done += 1
                if not ok:
                    results[gid] = {"status": "error", "error": err, "seconds": round(dt, 2)}
                else:
                    s_nodes, s_edges, s_pe = load_stored(gid)
                    node_keys_ok = set(new_nodes) == set(s_nodes)
                    node_len_ok = new_nodes == s_nodes
                    edge_ok = new_edges == s_edges
                    pe_ok = new_pe == s_pe
                    exact = node_keys_ok and node_len_ok and edge_ok and pe_ok
                    results[gid] = {
                        "status": "exact_match" if exact else "mismatch",
                        "node_keys_ok": node_keys_ok,
                        "node_len_ok": node_len_ok,
                        "edge_ok": edge_ok,
                        "pe_ok": pe_ok,
                        "stored_nodes": len(s_nodes),
                        "new_nodes": len(new_nodes),
                        "stored_edges": len(s_edges),
                        "new_edges": len(new_edges),
                        "only_stored_edges": len(s_edges - new_edges),
                        "only_new_edges": len(new_edges - s_edges),
                        "stored_pe": s_pe,
                        "new_pe": new_pe,
                        "seconds": round(dt, 2),
                    }
                if done % 20 == 0 or done == len(todo):
                    write_json(res_file, results)
                    c = Counter(v["status"] for v in results.values())
                    elapsed = time.time() - t0
                    rate = done / max(elapsed, 1e-6)
                    eta = (len(todo) - done) / rate if rate > 0 else 0
                    print(f"  [extract] {done}/{len(todo)} {dict(c)} elapsed={elapsed/60:.1f}m ETA={eta/60:.1f}m", flush=True)
        write_json(res_file, results)

    summary = Counter(v["status"] for v in results.values())
    print(f"Verification summary ({len(results)} graphs): {dict(summary)}", flush=True)
    mismatches = {k: v for k, v in results.items() if v["status"] != "exact_match"}
    if mismatches:
        print(f"Non-exact graphs ({len(mismatches)}):", json.dumps(list(mismatches.items())[:10], indent=2), flush=True)

    if not args.apply:
        return

    matched_gids = {gid for gid, v in results.items() if v["status"] == "exact_match"}
    before_blockers = Counter(b for r in catalog for b in r["blockers"])
    before_strict = sum(bool(r["strict_eligible"]) for r in catalog)

    cleared = 0
    for r in catalog:
        if "exact_graph_extractor_unverified" in r["blockers"] and r["graph_id"] in matched_gids:
            r["graph_extractor"] = EXPECTED_SHA
            r["graph_protocol"] = EXPECTED_PROTOCOL
            r["blockers"] = [b for b in r["blockers"] if b != "exact_graph_extractor_unverified"]
            r["strict_eligible"] = not r["blockers"]
            cleared += 1

    after_blockers = Counter(b for r in catalog for b in r["blockers"])
    after_strict = sum(bool(r["strict_eligible"]) for r in catalog)
    write_json(root / "audit/catalog.json", catalog)

    # Rebuild views using the exact same deterministic split logic
    sys.path.insert(0, str(SWERANK_ROOT / "training"))
    from verify_github_blockers import rebuild_split_views
    rebuild_split_views(root, catalog)

    fields = sorted({k for r in catalog for k in r})
    csv_tmp = root / "issues_inventory.csv.tmp"
    with csv_tmp.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in catalog:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in row.items()})
    csv_tmp.replace(root / "issues_inventory.csv")

    strict_rows = [r for r in catalog if r["strict_eligible"]]
    emb_idx_rows = pq.read_table(root / "embeddings/index.parquet", columns=["kind", "issue_id", "graph_id", "embedding_index"]).to_pylist()
    fn_null_by_graph = Counter()
    issue_idx = {}
    for r in emb_idx_rows:
        if r["kind"] == "issue":
            issue_idx[r["issue_id"]] = r["embedding_index"]
        elif r["kind"] == "function" and r["embedding_index"] is None:
            fn_null_by_graph[r["graph_id"]] += 1
    coverage = {}
    for family in ("strict", "provisional"):
        subset = strict_rows if family == "strict" else [r for r in catalog if r["structural_eligible"]]
        graphs = {r["graph_id"] for r in subset}
        coverage[family] = {
            "issues": len(subset),
            "missing_query_vectors": sum(issue_idx.get(r["issue_id"]) is None for r in subset),
            "missing_function_vectors": sum(fn_null_by_graph[g] for g in graphs),
            "issues_with_complete_vectors": sum(
                issue_idx.get(r["issue_id"]) is not None and fn_null_by_graph[r["graph_id"]] == 0 for r in subset
            ),
        }
    write_json(root / "embeddings/coverage_by_view.json", coverage)

    manifest = read_json(root / "manifest.json")
    manifest["strict_eligible_issues"] = after_strict
    manifest["strict_case_counts"] = dict(Counter(r["case"] for r in strict_rows))
    manifest["strict_canonical_navigation_issues"] = sum(bool(r["canonical_path"]) for r in strict_rows)
    manifest["strict_blocker_counts"] = dict(after_blockers)
    manifest["embedding_coverage_by_family"] = coverage
    write_json(root / "manifest.json", manifest)

    gaps = read_json(root / "audit/gaps.json")
    gaps["blockers"] = dict(after_blockers)
    write_json(root / "audit/gaps.json", gaps)

    report = {
        "extractor_sha256": EXPECTED_SHA,
        "protocol": EXPECTED_PROTOCOL,
        "graphs_checked": len(results),
        "graph_status_counts": dict(summary),
        "non_exact_graphs": mismatches,
        "issues_cleared": cleared,
        "strict_eligible_before": before_strict,
        "strict_eligible_after": after_strict,
        "blockers_before": dict(before_blockers),
        "blockers_after": dict(after_blockers),
    }
    write_json(root / "audit/graph_extractor_verification_report.json", report)

    checksums = read_json(root / "checksums.json")
    for rel in (
        "audit/catalog.json",
        "derived/training_views.json",
        "issues_inventory.csv",
        "embeddings/coverage_by_view.json",
        "manifest.json",
        "audit/gaps.json",
        "audit/graph_extractor_verification_report.json",
    ):
        with (root / rel).open("rb") as f:
            checksums[rel] = hashlib.file_digest(f, "sha256").hexdigest()
    write_json(root / "checksums.json", checksums)
    print(json.dumps({k: v for k, v in report.items() if k != "non_exact_graphs"}, indent=2))
    print("Run: python validate_final_data.py . --hashes")


if __name__ == "__main__":
    main()
