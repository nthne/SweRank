"""Self-contained, resumable GPU encoder for exported missing_functions.parquet.

Matches the frozen collector protocol exactly:
  - Model: Salesforce/SweRankEmbed-Small
  - Revision: 745d2a06103a66d3cfa600aa52fc0d3523010daa
  - max_seq_length: 2048
  - No prompt (function text is already path + "\\n" + qualname + "\\n" + source_code)
  - Output: L2-normalized float32 (N, 768)

Designed for Colab / Kaggle / Linux GPU servers:
  - Length-sorted batching cuts padding waste dramatically.
  - Saves per-chunk .npy checkpoints every --chunk-size vectors so disconnects are safe.
  - Produces function_new.npy + function_new_keys.json + receipt.json to merge back locally.

Example:
  pip install -q "sentence-transformers>=3.4,<6" einops pyarrow numpy
  python training/gpu_encode_functions.py missing_functions.parquet --output encoded_out --batch-size 64
"""
import argparse
import hashlib
import json
from pathlib import Path
import time

import numpy as np
import pyarrow.parquet as pq

MODEL = "Salesforce/SweRankEmbed-Small"
REVISION = "745d2a06103a66d3cfa600aa52fc0d3523010daa"
MAX_TOKENS = 2048
DIM = 768


def write_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha256_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input_parquet", type=Path, help="Path to missing_functions.parquet")
    p.add_argument("--output", type=Path, default=Path("encoded_functions_out"), help="Output directory")
    p.add_argument("--batch-size", type=int, default=64, help="Lower to 16-32 on T4 if OOM on 2048-token batches")
    p.add_argument("--chunk-size", type=int, default=20000, help="Checkpoint chunk size")
    p.add_argument("--dtype", choices=["auto", "bf16", "fp16", "fp32"], default="auto")
    p.add_argument("--device", default="auto", help="auto, cuda, cuda:0, mps, cpu")
    args = p.parse_args()

    import torch
    from sentence_transformers import SentenceTransformer

    out_dir = args.output.resolve()
    ckpt_dir = out_dir / "chunks"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    device = ("cuda" if torch.cuda.is_available() else "cpu") if args.device == "auto" else args.device
    if args.dtype == "auto":
        if device.startswith("cuda"):
            amp_dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        else:
            amp_dtype = torch.float32
    else:
        amp_dtype = {"bf16": torch.bfloat16, "fp16": torch.float16, "fp32": torch.float32}[args.dtype]

    print(f"Device: {device} | Model dtype: {amp_dtype}", flush=True)
    if device.startswith("cuda"):
        props = torch.cuda.get_device_properties(0)
        print(f"GPU: {props.name} ({props.total_memory / 1e9:.1f} GB VRAM)", flush=True)

    print(f"Reading {args.input_parquet}...", flush=True)
    table = pq.read_table(args.input_parquet, columns=["cache_key", "text"])
    keys = table["cache_key"].to_pylist()
    texts = table["text"].to_pylist()
    total = len(keys)
    assert total == len(texts) and len(set(keys)) == total, "Duplicate or misaligned cache_key rows"
    print(f"Loaded {total:,} unique functions.", flush=True)

    # Sort globally by text length to eliminate padding waste across batches
    order = sorted(range(total), key=lambda i: len(texts[i]))
    ordered_keys = [keys[i] for i in order]
    ordered_texts = [texts[i] for i in order]
    del keys, texts, table

    # Persist exact key order immediately so resume is deterministic
    keys_path = out_dir / "function_new_keys.json"
    if keys_path.exists():
        saved_keys = json.loads(keys_path.read_text(encoding="utf-8"))
        if saved_keys != ordered_keys:
            raise RuntimeError(f"Existing checkpoint keys in {out_dir} do not match input parquet; use a new --output dir.")
    else:
        write_json(keys_path, ordered_keys)

    num_chunks = (total + args.chunk_size - 1) // args.chunk_size
    done_chunks = sum(1 for ci in range(num_chunks) if (ckpt_dir / f"chunk_{ci:05d}.npy").exists())
    if done_chunks == num_chunks:
        print("All chunks already encoded; proceeding to pack.", flush=True)
    else:
        print(f"Loading {MODEL}@{REVISION}...", flush=True)
        model_kwargs = {"torch_dtype": amp_dtype} if device.startswith("cuda") else {}
        model = SentenceTransformer(
            MODEL,
            revision=REVISION,
            device=device,
            trust_remote_code=True,
            model_kwargs=model_kwargs,
        )
        model.max_seq_length = MAX_TOKENS
        model.eval()

        t_start = time.time()
        encoded_this_run = 0
        for ci in range(num_chunks):
            c_path = ckpt_dir / f"chunk_{ci:05d}.npy"
            s = ci * args.chunk_size
            e = min(s + args.chunk_size, total)
            if c_path.exists():
                continue
            chunk_texts = ordered_texts[s:e]
            # Longer sequences near the end: dynamically halve batch size on OOM
            bs = args.batch_size
            while True:
                try:
                    with torch.inference_mode():
                        vecs = model.encode(
                            chunk_texts,
                            batch_size=bs,
                            normalize_embeddings=True,
                            convert_to_numpy=True,
                            show_progress_bar=False,
                        ).astype(np.float32)
                    break
                except RuntimeError as exc:
                    if "out of memory" in str(exc).lower() and bs > 1:
                        bs = max(1, bs // 2)
                        print(f"  OOM on chunk {ci} (max_len={len(chunk_texts[-1])} chars); retrying with batch_size={bs}...", flush=True)
                        torch.cuda.empty_cache()
                    else:
                        raise
            if vecs.shape != (e - s, DIM) or not np.isfinite(vecs).all():
                raise RuntimeError(f"Invalid vectors in chunk {ci}: shape={vecs.shape}")
            tmp_c = c_path.with_suffix(".npy.tmp")
            with tmp_c.open("wb") as f:
                np.save(f, vecs)
            tmp_c.replace(c_path)
            encoded_this_run += (e - s)
            elapsed = max(time.time() - t_start, 1e-6)
            rate = encoded_this_run / elapsed
            remaining = sum(
                min((cj + 1) * args.chunk_size, total) - cj * args.chunk_size
                for cj in range(ci + 1, num_chunks)
                if not (ckpt_dir / f"chunk_{cj:05d}.npy").exists()
            )
            eta_min = (remaining / rate / 60) if rate > 0 else 0
            norms = np.linalg.norm(vecs, axis=1)
            print(
                f"  chunk {ci + 1}/{num_chunks} ({e:,}/{total:,}) "
                f"rate={rate:.1f} vec/s ETA={eta_min:.1f}m norms={norms.min():.4f}..{norms.max():.4f}",
                flush=True,
            )

    print("Packing chunks into function_new.npy...", flush=True)
    final_npy = out_dir / "function_new.npy"
    tmp_npy = final_npy.with_suffix(".npy.tmp")
    out = np.lib.format.open_memmap(tmp_npy, mode="w+", dtype=np.float32, shape=(total, DIM))
    for ci in range(num_chunks):
        s = ci * args.chunk_size
        e = min(s + args.chunk_size, total)
        out[s:e] = np.load(ckpt_dir / f"chunk_{ci:05d}.npy")
    del out
    tmp_npy.replace(final_npy)

    receipt = {
        "model": MODEL,
        "revision": REVISION,
        "max_tokens": MAX_TOKENS,
        "dimension": DIM,
        "dtype": "float32",
        "rows": total,
        "npy_bytes": final_npy.stat().st_size,
        "npy_sha256": sha256_file(final_npy),
        "keys_sha256": sha256_file(keys_path),
    }
    write_json(out_dir / "receipt.json", receipt)
    print("DONE! Receipt:", json.dumps(receipt, indent=2), flush=True)
    print(f"Download {final_npy}, {keys_path}, and {out_dir / 'receipt.json'} back to your local machine.", flush=True)


if __name__ == "__main__":
    main()
