# Hướng dẫn encode 651,790 function vector trên GPU

Toàn bộ `1,202/1,202` query vector đã được encode sẵn trên máy local.
Chỉ còn **651,790** `cache_key` function duy nhất (~`2.002 GB` `.npy` float32, dùng chung cho `1,155,169` dòng thiếu).

## Bước 1 — Export file text gọn nhẹ trên máy local (chỉ 1 lần)

Thay vì upload cả ~10 GB `final_data`, chạy lệnh sau để xuất duy nhất `missing_functions.parquet` (nén ZSTD):

```powershell
python training\export_missing_functions.py D:\Hust\nam4\prj3\train\final_data --output missing_functions.parquet
```

*(Tùy chọn: thêm `--strict-only` nếu chỉ muốn encode phần phục vụ tập `strict`.)*

## Bước 2 — Chạy trên máy GPU (Colab / Kaggle / server)

```bash
git clone https://github.com/nthne/SweRank.git
cd SweRank
pip install -q "sentence-transformers>=3.4,<6" einops pyarrow numpy

# Upload missing_functions.parquet vào thư mục hiện tại rồi chạy:
python training/gpu_encode_functions.py missing_functions.parquet \
  --output encoded_functions_out \
  --batch-size 64 \
  --chunk-size 20000
```

- Script tự chọn `bf16` (A100/L4/RTX 30xx/40xx) hoặc `fp16` (T4), sắp xếp theo độ dài để giảm padding, tự giảm `batch_size` nếu OOM và **lưu checkpoint sau mỗi 20,000 vector** (chạy lại đúng lệnh sẽ tự resume).
- Xong sẽ tạo 3 file trong `encoded_functions_out/`:
  - `function_new.npy` (~`2.00 GB`)
  - `function_new_keys.json`
  - `receipt.json`

## Bước 3 — Tải 3 file về máy local và ghép vào `final_data`

```powershell
python training\merge_function_embeddings.py D:\Hust\nam4\prj3\train\final_data .\encoded_functions_out
python D:\Hust\nam4\prj3\train\final_data\validate_final_data.py D:\Hust\nam4\prj3\train\final_data --hashes
```

`validate_final_data.py --hashes` sẽ kiểm tra SHA256, norm ≈ 1.0 và sai số cosine `< 2e-5` với `raw/retrieval_rankings.parquet`.
