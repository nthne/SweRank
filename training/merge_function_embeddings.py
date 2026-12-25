"""Merge GPU-encoded function_new.npy + function_new_keys.json back into final_data."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

DIM = 768


def read_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def write_json(p, value):
    p = Path(p)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def sha256_file(p):
    with Path(p).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="Path to final_data")
    p.add_argument("encoded_dir", type=Path, help="Directory containing function_new.npy, function_new_keys.json, receipt.json")
    args = p.parse_args()

    root = args.root.resolve()
    enc = args.encoded_dir.resolve()
    npy_path = enc / "function_new.npy"
    keys_path = enc / "function_new_keys.json"
    receipt_path = enc / "receipt.json"

    receipt = read_json(receipt_path)
    assert sha256_file(npy_path) == receipt["npy_sha256"], "function_new.npy SHA256 mismatch!"
    assert sha256_file(keys_path) == receipt["keys_sha256"], "function_new_keys.json SHA256 mismatch!"
    assert receipt["dimension"] == DIM

    new_keys = read_json(keys_path)
    new_vecs = np.load(npy_path, mmap_mode="r")
    assert new_vecs.shape == (len(new_keys), DIM)
    for start in range(0, len(new_vecs), 20000):
        chunk = new_vecs[start : start + 20000]
        assert np.isfinite(chunk).all(), f"Non-finite values at offset {start}"
        assert np.allclose(np.linalg.norm(chunk, axis=1), 1.0, atol=0.01), f"Unnormalized vectors at offset {start}"

    fn_npy = root / "embeddings/function.npy"
    existing = np.load(fn_npy, mmap_mode="r")
    needed_space = existing.nbytes + new_vecs.nbytes + 512 * 1024**2
    free_space = shutil.disk_usage(root).free
    if free_space < needed_space:
        raise RuntimeError(f"Need ~{needed_space/1e9:.2f} GB free at {root}, have {free_space/1e9:.2f} GB.")

    # Load existing key -> embedding_index mapping from index.parquet
    idx_path = root / "embeddings/index.parquet"
    pf = pq.ParquetFile(idx_path)
    idx_schema = pf.schema_arrow
    idx_rows = pf.read().to_pylist()
    del pf

    fn_key_to_idx = {}
    for r in idx_rows:
        if r["kind"] == "function" and r["embedding_index"] is not None:
            fn_key_to_idx.setdefault(r["cache_key"], int(r["embedding_index"]))

    # Append only keys not already present
    to_add_positions = [i for i, k in enumerate(new_keys) if k not in fn_key_to_idx]
    base_idx = existing.shape[0]
    total_rows = base_idx + len(to_add_positions)
    print(f"Appending {len(to_add_positions):,} new vectors to embeddings/function.npy ({base_idx:,} -> {total_rows:,})...")

    tmp_npy = fn_npy.with_suffix(".npy.tmp")
    out = np.lib.format.open_memmap(tmp_npy, mode="w+", dtype=np.float32, shape=(total_rows, DIM))
    out[:base_idx] = existing
    for start in range(0, len(to_add_positions), 20000):
        batch_pos = to_add_positions[start : start + 20000]
        out[base_idx + start : base_idx + start + len(batch_pos)] = new_vecs[batch_pos]
    del out
    del existing
    del new_vecs
    tmp_npy.replace(fn_npy)

    new_key_set = set()
    for offset, pos in enumerate(to_add_positions):
        ck = new_keys[pos]
        fn_key_to_idx[ck] = base_idx + offset
        new_key_set.add(ck)

    filled_rows = 0
    reused_rows = 0
    for r in idx_rows:
        if r["kind"] == "function" and r["embedding_index"] is None:
            if r["cache_key"] in fn_key_to_idx:
                r["embedding_index"] = fn_key_to_idx[r["cache_key"]]
                r["status"] = "encoded_gpu" if r["cache_key"] in new_key_set else "reused_cache"
                filled_rows += 1
                if r["cache_key"] not in new_key_set:
                    reused_rows += 1
    print(f"Updated embeddings/index.parquet: filled={filled_rows:,} (reused={reused_rows:,})")

    tmp_idx = idx_path.with_suffix(".parquet.tmp")
    pq.write_table(pa.Table.from_pylist(idx_rows, schema=idx_schema), tmp_idx, compression="zstd")
    tmp_idx.replace(idx_path)

    # Update raw/functions.parquet embedding_index
    fn_pair_to_idx = {(r["graph_id"], r["node_id"]): r["embedding_index"] for r in idx_rows if r["kind"] == "function"}
    fn_path = root / "raw/functions.parquet"
    fn_pf = pq.ParquetFile(fn_path)
    fn_tmp = fn_path.with_suffix(".parquet.tmp")
    with pq.ParquetWriter(fn_tmp, fn_pf.schema_arrow, compression="zstd") as writer:
        for batch in fn_pf.iter_batches(batch_size=16384):
            d = batch.to_pydict()
            d["embedding_index"] = [
                fn_pair_to_idx.get((g, n)) if e is None else e
                for g, n, e in zip(d["graph_id"], d["node_id"], d["embedding_index"])
            ]
            writer.write_table(pa.Table.from_pydict(d, schema=fn_pf.schema_arrow))
    del fn_pf
    fn_tmp.replace(fn_path)

    # Refresh manifests, coverage, gaps, checksums
    missing_cache = sum(1 for r in idx_rows if r["embedding_index"] is None)
    verified_cache = len(idx_rows) - missing_cache
    issue_count = int(np.load(root / "embeddings/issue.npy", mmap_mode="r").shape[0])
    counts = {
        "missing_cache": missing_cache,
        "function": total_rows,
        "verified_cache": verified_cache,
        "issue": issue_count,
    }
    emb_manifest = read_json(root / "embeddings/manifest.json")
    emb_manifest["counts"] = counts
    write_json(root / "embeddings/manifest.json", emb_manifest)

    catalog = read_json(root / "audit/catalog.json")
    fn_null_by_graph = Counter()
    issue_idx = {}
    for r in idx_rows:
        if r["kind"] == "issue":
            issue_idx[r["issue_id"]] = r["embedding_index"]
        elif r["kind"] == "function" and r["embedding_index"] is None:
            fn_null_by_graph[r["graph_id"]] += 1
    coverage = {}
    for family in ("strict", "provisional"):
        subset = [r for r in catalog if r["strict_eligible"]] if family == "strict" else [r for r in catalog if r["structural_eligible"]]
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

    gaps = read_json(root / "audit/gaps.json")
    gaps["missing_embeddings"] = missing_cache
    write_json(root / "audit/gaps.json", gaps)

    ds_manifest = read_json(root / "manifest.json")
    ds_manifest["embedding_counts"] = counts
    ds_manifest["embedding_coverage_by_family"] = coverage
    write_json(root / "manifest.json", ds_manifest)

    checksums = read_json(root / "checksums.json")
    for rel in (
        "embeddings/function.npy",
        "embeddings/index.parquet",
        "embeddings/manifest.json",
        "embeddings/coverage_by_view.json",
        "raw/functions.parquet",
        "audit/gaps.json",
        "manifest.json",
    ):
        checksums[rel] = sha256_file(root / rel)
    write_json(root / "checksums.json", checksums)

    print("Counts:", json.dumps(counts, indent=2))
    print("Coverage:", json.dumps(coverage, indent=2))
    print("Now run: python validate_final_data.py . --hashes")


if __name__ == "__main__":
    main()
