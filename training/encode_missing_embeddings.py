"""Encode missing SweRankEmbed-Small vectors (deduplicated by cache_key) for final_data.

Matches the frozen collector protocol in embeddings/manifest.json and config.json:
  - Model: Salesforce/SweRankEmbed-Small
  - Revision: 745d2a06103a66d3cfa600aa52fc0d3523010daa
  - max_seq_length: 2048
  - Issue query prompt: "Represent this query for searching relevant code: "
  - Function text: path + "\\n" + qualname + "\\n" + source_code (no prompt)
  - Output: L2-normalized float32 vectors, dim 768

Usage (recommended on a CUDA GPU machine):
  python training/encode_missing_embeddings.py D:/Hust/nam4/prj3/train/final_data --dry-run
  python training/encode_missing_embeddings.py D:/Hust/nam4/prj3/train/final_data --kind all --batch-size 64
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import time

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

MODEL = "Salesforce/SweRankEmbed-Small"
REVISION = "745d2a06103a66d3cfa600aa52fc0d3523010daa"
QUERY_PROMPT = "Represent this query for searching relevant code: "
MAX_TOKENS = 2048
DIM = 768


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def plan(root):
    idx_table = pq.read_table(root / "embeddings/index.parquet")
    rows = idx_table.to_pylist()
    existing_keys = {"issue": {}, "function": {}}
    missing_unique = {"issue": set(), "function": set()}
    missing_rows = {"issue": 0, "function": 0}
    for r in rows:
        k = r["kind"]
        if r["embedding_index"] is not None:
            existing_keys[k].setdefault(r["cache_key"], int(r["embedding_index"]))
        else:
            missing_rows[k] += 1
            missing_unique[k].add(r["cache_key"])
    reuse = {k: missing_unique[k] & set(existing_keys[k]) for k in ("issue", "function")}
    to_encode = {k: missing_unique[k] - set(existing_keys[k]) for k in ("issue", "function")}
    return rows, existing_keys, reuse, to_encode, missing_rows


def collect_texts(root, needed_issue_keys, needed_fn_keys, rows):
    issue_key_by_id = {r["issue_id"]: r["cache_key"] for r in rows if r["kind"] == "issue" and r["embedding_index"] is None}
    fn_key_by_pair = {
        (r["graph_id"], r["node_id"]): r["cache_key"]
        for r in rows
        if r["kind"] == "function" and r["embedding_index"] is None
    }
    issue_texts = {}
    if needed_issue_keys:
        with (root / "raw/issues.jsonl").open(encoding="utf-8") as f:
            for line in f:
                item = json.loads(line)
                ck = issue_key_by_id.get(item["issue_id"])
                if ck in needed_issue_keys and ck not in issue_texts:
                    issue_texts[ck] = item["query_used"]
    fn_texts = {}
    if needed_fn_keys:
        pf = pq.ParquetFile(root / "raw/functions.parquet")
        for batch in pf.iter_batches(batch_size=8192, columns=["graph_id", "node_id", "path", "qualname", "source_code"]):
            for item in batch.to_pylist():
                ck = fn_key_by_pair.get((item["graph_id"], item["node_id"]))
                if ck in needed_fn_keys and ck not in fn_texts:
                    fn_texts[ck] = item["path"] + "\n" + item["qualname"] + "\n" + item["source_code"]
            if len(fn_texts) == len(needed_fn_keys):
                break
    return issue_texts, fn_texts


def append_npy_rows(npy_path, new_vectors):
    """Append float32 (N, DIM) array to an existing .npy file cleanly via temp rewrite."""
    existing = np.load(npy_path, mmap_mode="r")
    combined_tmp = npy_path.with_suffix(".npy.tmp")
    total_rows = existing.shape[0] + new_vectors.shape[0]
    out = np.lib.format.open_memmap(combined_tmp, mode="w+", dtype=np.float32, shape=(total_rows, DIM))
    out[: existing.shape[0]] = existing
    out[existing.shape[0] :] = new_vectors
    del out
    del existing
    combined_tmp.replace(npy_path)


def encode_group(model, keys, text_map, batch_size, prompt=None, checkpoint_path=None, save_every=2000):
    ordered_keys = sorted(keys)
    done_count = 0
    if checkpoint_path and checkpoint_path.exists():
        meta_path = checkpoint_path.with_suffix(".keys.json")
        if meta_path.exists():
            saved_keys = read_json(meta_path)
            if saved_keys == ordered_keys[: len(saved_keys)]:
                done_count = len(saved_keys)
                print(f"Resuming from checkpoint: {done_count}/{len(ordered_keys)} vectors")

    total = len(ordered_keys)
    if checkpoint_path:
        buf = np.lib.format.open_memmap(
            checkpoint_path,
            mode="r+" if done_count > 0 else "w+",
            dtype=np.float32,
            shape=(total, DIM),
        )
    else:
        buf = np.empty((total, DIM), dtype=np.float32)

    t0 = time.time()
    next_save = done_count + save_every
    for start in range(done_count, total, batch_size):
        batch_keys = ordered_keys[start : start + batch_size]
        texts = [text_map[k] for k in batch_keys]
        kwargs = dict(batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False, convert_to_numpy=True)
        if prompt:
            kwargs["prompt"] = prompt
        vecs = model.encode(texts, **kwargs).astype(np.float32)
        if not np.isfinite(vecs).all():
            raise RuntimeError(f"Non-finite embeddings encountered at offset {start}")
        buf[start : start + len(batch_keys)] = vecs
        done = start + len(batch_keys)
        if done >= next_save or done == total:
            elapsed = max(time.time() - t0, 1e-6)
            rate = (done - done_count) / elapsed
            eta = (total - done) / rate if rate > 0 else 0
            print(f"  {done}/{total} ({rate:.1f} vec/s, ETA {eta/60:.1f} min)", flush=True)
            if checkpoint_path:
                buf.flush()
                write_json(checkpoint_path.with_suffix(".keys.json"), ordered_keys[:done])
            next_save = done + save_every
    result = np.array(buf, dtype=np.float32, copy=False)
    return ordered_keys, result


def update_metadata(root, rows, existing_keys, new_counts):
    manifest_path = root / "embeddings/manifest.json"
    manifest = read_json(manifest_path)
    missing_cache = sum(1 for r in rows if r["embedding_index"] is None)
    verified_cache = len(rows) - missing_cache
    manifest["counts"] = {
        "missing_cache": missing_cache,
        "function": new_counts["function"],
        "verified_cache": verified_cache,
        "issue": new_counts["issue"],
    }
    write_json(manifest_path, manifest)

    # Refresh coverage_by_view.json
    catalog = read_json(root / "audit/catalog.json")
    fn_null_by_graph = Counter()
    issue_idx = {}
    for r in rows:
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
    ds_manifest["embedding_counts"] = manifest["counts"]
    ds_manifest["embedding_coverage_by_family"] = coverage
    write_json(root / "manifest.json", ds_manifest)

    # Refresh raw/functions.parquet and raw/issues.jsonl embedding_index? Keep explicit note:
    # validate_final_data.py reads raw/functions.parquet and raw/issues.jsonl embedding_index!
    fn_map = {(r["graph_id"], r["node_id"]): r["embedding_index"] for r in rows if r["kind"] == "function"}
    fn_path = root / "raw/functions.parquet"
    fn_tmp = fn_path.with_suffix(".parquet.tmp")
    pf = pq.ParquetFile(fn_path)
    with pq.ParquetWriter(fn_tmp, pf.schema_arrow, compression="zstd") as writer:
        for batch in pf.iter_batches(batch_size=8192):
            data = batch.to_pydict()
            data["embedding_index"] = [
                fn_map[(g, n)] if e is None else e
                for g, n, e in zip(data["graph_id"], data["node_id"], data["embedding_index"])
            ]
            writer.write_table(pa.Table.from_pydict(data, schema=pf.schema_arrow))
    del pf
    fn_tmp.replace(fn_path)

    issues_path = root / "raw/issues.jsonl"
    issues_tmp = issues_path.with_suffix(".jsonl.tmp")
    with issues_path.open(encoding="utf-8") as src, issues_tmp.open("w", encoding="utf-8") as dst:
        for line in src:
            item = json.loads(line)
            if item["embedding_index"] is None and issue_idx.get(item["issue_id"]) is not None:
                item["embedding_index"] = issue_idx[item["issue_id"]]
            dst.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
    issues_tmp.replace(issues_path)

    # Refresh checksums for modified files
    checksums = read_json(root / "checksums.json")
    for rel in (
        "embeddings/issue.npy",
        "embeddings/function.npy",
        "embeddings/index.parquet",
        "embeddings/manifest.json",
        "embeddings/coverage_by_view.json",
        "audit/gaps.json",
        "manifest.json",
        "raw/functions.parquet",
        "raw/issues.jsonl",
    ):
        with (root / rel).open("rb") as f:
            checksums[rel] = hashlib.file_digest(f, "sha256").hexdigest()
    write_json(root / "checksums.json", checksums)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="Path to final_data directory")
    p.add_argument("--kind", choices=["issue", "function", "all"], default="all")
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--device", default="auto", help="auto, cuda, or cpu")
    p.add_argument("--local-files-only", action="store_true")
    p.add_argument("--work-dir", type=Path, default=None, help="Checkpoint directory (put on drive with free space)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    root = args.root.resolve()
    rows, existing_keys, reuse, to_encode, missing_rows = plan(root)
    est_bytes = {
        "issue": len(to_encode["issue"]) * DIM * 4,
        "function": len(to_encode["function"]) * DIM * 4,
    }
    summary = {
        "missing_rows": missing_rows,
        "reusable_from_existing_cache_key": {k: len(v) for k, v in reuse.items()},
        "unique_keys_to_encode": {k: len(v) for k, v in to_encode.items()},
        "estimated_new_npy_gb": {k: round(v / 1e9, 3) for k, v in est_bytes.items()},
        "free_gb_at_root": round(shutil.disk_usage(root).free / 1e9, 3),
    }
    print(json.dumps(summary, indent=2))
    if args.dry_run:
        return

    kinds = ["issue", "function"] if args.kind == "all" else [args.kind]
    # Need space for existing + new during safe atomic rewrite of .npy
    cur_issue_bytes = (root / "embeddings/issue.npy").stat().st_size
    cur_fn_bytes = (root / "embeddings/function.npy").stat().st_size
    needed = 0
    if "issue" in kinds:
        needed += cur_issue_bytes + est_bytes["issue"]
    if "function" in kinds:
        needed += cur_fn_bytes + est_bytes["function"]
    needed += 512 * 1024**2
    free = shutil.disk_usage(root).free
    if free < needed:
        raise RuntimeError(
            f"Insufficient free space at {root}: need ~{needed/1e9:.2f} GB for atomic update, have {free/1e9:.2f} GB."
        )

    import os
    if args.local_files_only:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    import torch
    from sentence_transformers import SentenceTransformer

    device = ("cuda" if torch.cuda.is_available() else "cpu") if args.device == "auto" else args.device
    print(f"Loading {MODEL}@{REVISION} on {device}...")
    model = SentenceTransformer(
        MODEL,
        revision=REVISION,
        device=device,
        trust_remote_code=True,
        local_files_only=args.local_files_only,
    )
    model.max_seq_length = MAX_TOKENS

    need_i = to_encode["issue"] if "issue" in kinds else set()
    need_f = to_encode["function"] if "function" in kinds else set()
    issue_texts, fn_texts = collect_texts(root, need_i, need_f, rows)
    assert len(issue_texts) == len(need_i), f"Missing issue texts: {len(need_i) - len(issue_texts)}"
    assert len(fn_texts) == len(need_f), f"Missing function texts: {len(need_f) - len(fn_texts)}"

    work_dir = args.work_dir or (root / "embeddings/.work")
    work_dir.mkdir(parents=True, exist_ok=True)
    new_counts = {
        "issue": int(np.load(root / "embeddings/issue.npy", mmap_mode="r").shape[0]),
        "function": int(np.load(root / "embeddings/function.npy", mmap_mode="r").shape[0]),
    }

    for kind, need, text_map, prompt in (
        ("issue", need_i, issue_texts, QUERY_PROMPT),
        ("function", need_f, fn_texts, None),
    ):
        if kind not in kinds:
            continue
        if need:
            print(f"Encoding {len(need)} unique {kind} vectors...")
            ckpt = work_dir / f"{kind}_new.npy"
            ordered_keys, vecs = encode_group(model, need, text_map, args.batch_size, prompt=prompt, checkpoint_path=ckpt)
            base_idx = new_counts[kind]
            append_npy_rows(root / f"embeddings/{kind}.npy", vecs)
            for offset, ck in enumerate(ordered_keys):
                existing_keys[kind][ck] = base_idx + offset
            new_counts[kind] += len(ordered_keys)

    for r in rows:
        if r["embedding_index"] is None:
            k = r["kind"]
            if k in kinds and r["cache_key"] in existing_keys[k]:
                r["embedding_index"] = existing_keys[k][r["cache_key"]]
                r["status"] = "encoded_local" if r["cache_key"] in (need_i if k == "issue" else need_f) else "reused_cache"

    idx_path = root / "embeddings/index.parquet"
    idx_tmp = idx_path.with_suffix(".parquet.tmp")
    schema = pq.ParquetFile(idx_path).schema_arrow
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), idx_tmp, compression="zstd")
    idx_tmp.replace(idx_path)

    update_metadata(root, rows, existing_keys, new_counts)
    print("Done. Run: python validate_final_data.py . --hashes")


if __name__ == "__main__":
    main()
