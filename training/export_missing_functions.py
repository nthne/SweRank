"""Export only the missing unique production function texts for compact GPU encoding.

Reads final_data read-only and writes a ZSTD-compressed Parquet with columns:
  - cache_key (string, unique, sorted)
  - text (string: path + "\\n" + qualname + "\\n" + source_code)

This avoids uploading the full ~10 GB final_data package to a GPU machine.
"""
import argparse
import hashlib
import json
from pathlib import Path
import time

import pyarrow as pa
import pyarrow.parquet as pq

MODEL = "Salesforce/SweRankEmbed-Small"
REVISION = "745d2a06103a66d3cfa600aa52fc0d3523010daa"
MAX_TOKENS = 2048
DIM = 768


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="Path to final_data directory")
    p.add_argument("--output", type=Path, required=True, help="Output parquet path")
    p.add_argument("--strict-only", action="store_true", help="Export only functions needed by strict-eligible issues")
    args = p.parse_args()

    root = args.root.resolve()
    out_path = args.output.resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    allowed_graphs = None
    if args.strict_only:
        catalog = json.loads((root / "audit/catalog.json").read_text(encoding="utf-8"))
        allowed_graphs = {r["graph_id"] for r in catalog if r.get("strict_eligible")}
        print(f"Filtering to strict-only graphs: {len(allowed_graphs)}")

    print("Scanning embeddings/index.parquet...")
    idx_table = pq.read_table(root / "embeddings/index.parquet", columns=["kind", "graph_id", "node_id", "cache_key", "embedding_index"])
    existing_fn_keys = set()
    needed_key_by_pair = {}
    missing_rows = 0
    for r in idx_table.to_pylist():
        if r["kind"] != "function":
            continue
        if r["embedding_index"] is not None:
            existing_fn_keys.add(r["cache_key"])
        else:
            if allowed_graphs is not None and r["graph_id"] not in allowed_graphs:
                continue
            needed_key_by_pair[(r["graph_id"], r["node_id"])] = r["cache_key"]
            missing_rows += 1

    reusable_pairs = {pair for pair, ck in needed_key_by_pair.items() if ck in existing_fn_keys}
    unique_to_encode = {ck for ck in needed_key_by_pair.values() if ck not in existing_fn_keys}
    print(f"Missing rows: {missing_rows:,}; reusable existing keys: {len(reusable_pairs):,}; unique keys to export: {len(unique_to_encode):,}")

    print("Collecting texts from raw/functions.parquet...")
    texts_by_key = {}
    pf = pq.ParquetFile(root / "raw/functions.parquet")
    for batch in pf.iter_batches(batch_size=16384, columns=["graph_id", "node_id", "path", "qualname", "source_code"]):
        for g, n, path, qn, src in zip(
            batch["graph_id"].to_pylist(),
            batch["node_id"].to_pylist(),
            batch["path"].to_pylist(),
            batch["qualname"].to_pylist(),
            batch["source_code"].to_pylist(),
        ):
            ck = needed_key_by_pair.get((g, n))
            if ck is not None and ck in unique_to_encode and ck not in texts_by_key:
                texts_by_key[ck] = path + "\n" + qn + "\n" + src
        if len(texts_by_key) == len(unique_to_encode):
            break

    if len(texts_by_key) != len(unique_to_encode):
        raise RuntimeError(f"Missing {len(unique_to_encode) - len(texts_by_key)} function texts!")

    ordered_keys = sorted(texts_by_key)
    ordered_texts = [texts_by_key[k] for k in ordered_keys]
    schema = pa.schema([("cache_key", pa.string()), ("text", pa.string())])
    tmp_path = out_path.with_suffix(".parquet.tmp")
    pq.write_table(
        pa.table({"cache_key": ordered_keys, "text": ordered_texts}, schema=schema),
        tmp_path,
        compression="zstd",
        compression_level=6,
    )
    tmp_path.replace(out_path)

    with out_path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    meta = {
        "model": MODEL,
        "revision": REVISION,
        "max_tokens": MAX_TOKENS,
        "dimension": DIM,
        "dtype": "float32",
        "normalized": True,
        "strict_only": args.strict_only,
        "missing_rows": missing_rows,
        "reusable_pairs": len(reusable_pairs),
        "unique_keys": len(ordered_keys),
        "parquet_bytes": out_path.stat().st_size,
        "parquet_sha256": sha,
        "elapsed_seconds": round(time.time() - t0, 1),
    }
    meta_path = out_path.with_suffix(".meta.json")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(meta, indent=2))
    print(f"Wrote {out_path} ({out_path.stat().st_size / 1e6:.1f} MB) and {meta_path}")


if __name__ == "__main__":
    main()
