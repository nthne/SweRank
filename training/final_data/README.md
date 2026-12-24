# Final training dataset — 1.202 issue đủ điều kiện

Chỉ gồm **548 Case 1 + 339 Case 2 + 315 Case 3 được LLM chọn** sau loại benchmark và trùng lặp. Không chứa các issue chưa đạt điều kiện. Trong đó **1.170 production** và **32 Case 3 có path qua test**; 32 mẫu này có `scope=test_path_auxiliary`, giữ riêng khi train routing trên corpus production.

Đây là dữ liệu supervision từ function sửa trong PR và graph tĩnh, chưa phải chứng minh root cause thực thi. Case 3 qua review `issue-relevance-v1`; LLM có thể loại toàn bộ path nếu không liên quan hoặc mô tả không đủ chi tiết.

## File dùng trực tiếp

| File/thư mục | Thành phần |
| --- | --- |
| `selected_paths.jsonl` | **1.202 dòng**, mỗi dòng có query, Case, scope, selected path, source của các function trong path, link function/issue/PR và base commit. Đây là nhãn path; không coi tập function trên gold path là candidate pool inference. |
| `issues.csv` | Sheet 1.202 issue để kiểm tra thủ công, có scope và link. |
| `raw/` | Input issue, full function corpus, directed graph, full production ranking, file ranking và snapshot source có checksum. Chỉ liên kết tới 1.202 issue trong bộ này. |
| `teacher/` | Target/fix evidence, distances, canonical paths, action/reward labels và LLM reviews. `teacher/` là nhãn supervision của cả bộ, không chỉ 32 mẫu qua test. |
| `derived/` | Observation/candidate sets cho START/MOVE/STOP, target examples, Case 3 auxiliary và training views. |
| `embeddings/` | Vector float32 khôi phục từ cache, index và coverage. Index null là thiếu vector; không phải zero. |
| `splits/` | Train/val/test tách theo repository/fork/exact-duplicate group, seed 17. |
| `audit/`, `provenance/` | Validation, blocker/coverage và script/protocol dựng bộ dữ liệu. |
| `manifest.json`, `config.json`, `schema.json`, `checksums.json` | Số lượng, protocol, schema và checksum phiên bản cuối. |

Join bằng `issue_id`; join function bằng `graph_id` + `node_id`; join nhãn action bằng `state_id`.

## Đọc path labels

Python 3.11 trở lên. Có thể copy nguyên thư mục `final_data` sang máy khác; không cần API key/GitHub.

```python
import json
from pathlib import Path

root = Path("final_data")  # đổi theo đường dẫn trên máy
with (root / "selected_paths.jsonl").open(encoding="utf-8") as f:
    for line in f:
        sample = json.loads(line)
        if sample["scope"] == "test_path_auxiliary":
            continue  # còn 1.170 production issue; bỏ dòng này nếu cần cả 1.202
        query = sample["query"]
        path_label = sample["path"]
```

Để train navigation với candidate đầy đủ, dùng loader và split/cohort bên dưới. Không đưa target, gold path, PR diff hoặc teacher distance vào policy observation.

## Đọc decision data cho training

```powershell
cd D:\Hust\nam4\prj3\train\final_data
python -m pip install -r requirements.txt
python final_data_loader.py
python validate_final_data.py . --hashes
```

```python
from final_data_loader import NavigationData

data = NavigationData()  # qualified: đúng cohort 1.202 issue này
for observation, teacher in data.iter_decisions(
    "train", "D123-aux", include_teacher=True
):
    query = data.issues[observation["issue_ref"]]["query_used"]
    # Chỉ query + observation đã mở vào policy; teacher dùng riêng cho loss/reward.
    labels = teacher["labels"]
```

| Split | D12-full | D123-full | C3 production auxiliary |
| --- | ---: | ---: | ---: |
| train | 662 | 881 | 199 |
| val | 159 | 159 | 0 |
| test | 162 | 162 | 0 |

`D12-full` dùng Case 1/2; `D123-full` thêm Case 3; `D123-aux` bổ sung state từ path Case 3 LLM chọn, chỉ ở train. `D12-match`/`D123-match` là train cohort cùng kích thước để so sánh. Val/test dùng cùng membership giữa các arm. Không cộng lặp `stop_examples` nếu đã dùng next-hop decisions.

## Giới hạn dữ liệu

- Corpus retrieval chỉ embed/rank function production. Full graph vẫn giữ test; 32 path qua test không trở thành đường inference production và không tự thêm test vào ranking.
- Main protocol: Top-10 entry, tối đa 4 cạnh, inspection budget 10. Case 3 LLM giữ 1–5 cạnh; path 5 cạnh chỉ dùng auxiliary/ablation, không đổi Case gốc.
- Có **1,156,085 yêu cầu embedding thiếu cache**. Kiểm tra `embeddings/coverage_by_view.json` và encode phần thiếu trước khi dùng kiến trúc cần đủ vectors; không điền zero. Full text/graph/ranking được giữ để training dùng dữ liệu gốc.
- Tất cả 1.202 mẫu đạt điều kiện chọn path đã thống nhất. Family `strict` là gate provenance bổ sung theo research plan (text cutoff/patch/snapshot/graph version), hiện có **2 issue**; xem blocker theo issue trong `issues_inventory.csv`. Mặc định loader dùng cohort qualified theo yêu cầu hiện tại.
- Encoder dùng revision đóng băng, cap 2.048 token; giữ truncation metadata. Không đổi ranking/retriever âm thầm. Failure trajectories là baseline xác định; rollout policy/DAgger/RESTART cần sinh khi huấn luyện.

`audit/validation.json` là kết quả kiểm tra thực tế; `checksums.json` kiểm tra tính toàn vẹn. Không cần giữ các folder build/cache khác ngoài thư mục này.
