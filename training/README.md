# Dataset training: 1.202 issue đủ điều kiện

Phiên bản đóng băng ngày 23/12/2026: **548 Case 1 + 339 Case 2 + 315 Case 3 được LLM chọn**, đã loại benchmark và trùng lặp. Có **1.170 production** và **32 test-path auxiliary** (`scope=test_path_auxiliary`).

## Dùng ngay sau khi clone

`final_data/selected_paths.jsonl` có đủ **1.202 dòng** query + path label + source của các function trong path, cùng link function/issue/PR tại base commit. `final_data/issues.csv` là sheet cùng cohort. Những file này được lưu trực tiếp trong Git; đọc bằng Python chuẩn, không cần API key.

```python
import json
from pathlib import Path

with Path("training/final_data/selected_paths.jsonl").open(encoding="utf-8") as f:
    for line in f:
        sample = json.loads(line)
        # Nếu chỉ dùng production, bỏ scope == "test_path_auxiliary".
        query, path_label = sample["query"], sample["path"]
```

Function trên gold path là supervision; không dùng chính tập function này làm candidate pool inference hoặc đưa gold path vào policy features.

## Tải bộ đầy đủ để train navigation với full graph

Full package khoảng **9 GB**, gồm corpus function, graph, rankings, labels/decisions, vector cache và 1.008 snapshot. Các file lớn được phân phối qua [GitHub Release](https://github.com/nthne/SweRank/releases/tag/qualified-1202-20261223). Git checkout chỉ chứa path dataset, tài liệu, metadata và công cụ đọc; các bảng Parquet/NPY/snapshot chưa nằm trong checkout.

```powershell
python training/download_full.py
python -m pip install -r training/final_data/requirements.txt
python training/final_data/validate_final_data.py training/final_data --hashes
python training/final_data/final_data_loader.py
```

`download_full.py` chỉ tải khi Release có `READY.json` khớp inventory SHA256 đã pin trong `full_dataset.json`. Khi upload chưa xong, chưa thể tải bản full. Script kiểm checksum từng volume/file, giữ cache để chạy tiếp khi mạng lỗi và không ghi đè file đã bị sửa. Có thể chọn thư mục mới bằng `--output`.

Split: **881 train / 159 val / 162 test**, tách theo repository group. Xem [README của bộ đầy đủ](final_data/README.md) để hiểu `raw/`, `teacher/`, `derived/`, `embeddings/`, các cohort và join keys. Các vector chưa có cache được đánh dấu index null và thống kê trong `embeddings/coverage_by_view.json`; cần encode phần thiếu nếu trainer yêu cầu đủ vector.

## Kiểm tra đã chạy

- Validator: PASS cho 1.202 issue, full rankings, directed reachability, split và nhãn/observation separation.
- Export path: PASS cho 1.202 path, 1.726 cạnh và 2.948 vị trí function, gồm 32 mẫu qua test.
- Bản full có `checksums.json`; metadata checksum trong Git cũng là của **bản full**, nên chỉ chạy validator sau khi tải đủ.

`publish_full.py` là công cụ publish có resume cho chủ repo; dùng Git credential helper trong bộ nhớ, kiểm tra file nguồn và secret trước upload. Không có `.env` hay API token trong commit/dataset.
