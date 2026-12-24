# Chạy Case 3 với Cloudflare Gemini

Snapshot theo ngưỡng cũ **tối thiểu 2 hop**, được xác minh ngày 14/12/2026: **734 case / 330 repo**, gồm batch cũ 690 và batch bổ sung 44. Có 126 path cuối (103 production auxiliary, 23 test/unranked), 28 case bị LLM reject, 2 case cần manual check và 578 case dưới ngưỡng 2 hop. Báo cáo lịch sử: `outputs/case3-recovery-20261214/combined/verification.json`.

Ngưỡng hiện tại cho phép **1 hop = 2 node**. Đã audit 578 case: **154 case có 466 path 1 hop**, còn **424 case không có incoming path**. Trong 154 case có 128 case có path production và 26 case chỉ có test/unranked. Manifest sẵn để review: `outputs/case3-recovery-20261214/one-hop-audit/one_hop_manifest.csv`. Các case này chưa được LLM đánh giá theo ngưỡng mới; không tự coi chúng là accepted.

Code mới dựa trên `experiment/case3-reverse-recovery` tại commit `8379da6`.
Python 3.11+; đọc `.env` dùng `python-dotenv==1.1.0` đã có trong `requirements.txt`. Không cần Google API key.

## Dữ liệu và quy ước

- Case 3 gốc: target ngoài Top-10 và không có entry Top-10 tới target trong tối đa 4 cạnh của production graph.
- Recovery: duyệt ngược mọi simple path dài 1–5 cạnh từ target, lưu theo chiều caller → callee. Mặc định Gemini xét 1–5 cạnh. Có thể dùng `--min-hops 2` để giữ ngưỡng lịch sử.
- Gemini được chọn suffix 1/2/3/4/5 hop, bỏ các node đầu thừa, hoặc reject/uncertain. Path 1 hop phải có 2 node và 1 cạnh thật. Bỏ node giữa chỉ hợp lệ nếu graph có cạnh tắt thực; đường ngắn đó được enumerate riêng. Validator không cho tạo cạnh mới.
- Target là hàm sửa trong PR, chưa được xác minh là root cause. Teacher không thấy rank hoặc patch. Path được chấp nhận vẫn là oracle-derived và cần giữ ở auxiliary split.
- Full source được xác minh bằng checksum snapshot, hoặc full file tại base commit qua GitHub Contents API, kiểm tra Git blob SHA1 và SHA256 local. Graph excerpt chưa xác minh không đủ điều kiện accept.
- Recovery tự đọc `.env` tại repository root, kể cả khi chạy từ thư mục khác. Biến shell được ưu tiên hơn `.env`; tham số CLI được ưu tiên cho model/base URL. Không nội suy `${...}` trong giá trị token. Token không được ghi vào cache/prompt/report. Cache gắn với provider/model/prompt/payload/version; chạy lại dùng cache. `401/403` dừng ngay; retry có giới hạn cho lỗi tạm thời.

## Chạy Gemini sau khi có token

Điền token Cloudflare vào file `.env` tại repository root (file đã được Git ignore):

```dotenv
CLOUDFLARE_ACCOUNT_ID=def31e2cf1530789c604bdaa2abbfcf1
CF_AIG_TOKEN=your_gateway_token
```

Sau đó chạy trực tiếp, không cần export biến shell:

```powershell
python case3_recovery/reverse_case3.py --manifest outputs/case3-recovery-20261212/inventory-final/combined_manifest.csv --input outputs/case3-recovery-20261212/raw --output outputs/case3-recovery-20261212/review --workers 8
```

Mặc định model `google-ai-studio/gemini-3.1-pro-preview`, base URL
`https://gateway.ai.cloudflare.com/v1/{CLOUDFLARE_ACCOUNT_ID}/gemini/compat`, header `cf-aig-authorization: Bearer {CF_AIG_TOKEN}`.
Endpoint theo cấu hình người dùng; xem [Cloudflare OpenAI compatibility](https://developers.cloudflare.com/ai-gateway/usage/chat-completion/).
`--model` cho phép đổi model. `--provider openai` giữ hỗ trợ provider cũ qua `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`.

Smoke một case có path bằng `--instance-id 60c28b4620a2c044930dee3d2461ec058bf604252c2db113a3e4f38cd8a6085c` (Bermuda #612).
`--limit N` giới hạn số issue; mặc định xét tất cả. `--max-paths 0` là exhaustive, cap khác 0 đánh dấu incomplete và không xuất accepted cuối cùng.
`--workers 8` chạy tối đa 8 issue đồng thời; mặc định 1. Mỗi worker có kết nối SQLite riêng, dùng chung cache ở chế độ WAL và lưu checkpoint theo issue. Chạy lại cùng lệnh sẽ tái sử dụng các response hợp lệ trong cache.

Không có token thì dùng cùng lệnh với `--prepare-only`.

Live smoke đã thành công trên Bermuda #612: Gemini reject 2 candidate, accept 1 path dài 3 hop; validation không có lỗi. Client gửi User-Agent `SweRank-Case3-Recovery/2.0` để tránh lỗi 1010 do User-Agent mặc định của thư viện ([hướng dẫn Cloudflare](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/)). Một số response Gemini trả trực tiếp mảng review; client chỉ chuẩn hóa envelope thành `{"reviews": [...]}`, vẫn giữ toàn bộ kiểm tra từng record và từng cạnh.

## Cập nhật inventory khi có crawl mới

Chạy tại repository root. `outputs`, `work`, `datasets` được scan mặc định. Có thể truyền `--input <root1> <root2> ...`.

```powershell
python case3_recovery/inventory_case3.py --output outputs/case3-recovery-20261212/inventory-final
python case3_recovery/sync_case3_artifacts.py --manifest outputs/case3-recovery-20261212/inventory-final/missing_artifacts.csv --output outputs/case3-recovery-20261212/raw
python case3_recovery/inventory_case3.py --output outputs/case3-recovery-20261212/inventory-final
python case3_recovery/fetch_case3_sources.py --inventory outputs/case3-recovery-20261212/inventory-final/inventory.json --output outputs/case3-recovery-20261212/sources
python case3_recovery/reverse_case3.py --manifest outputs/case3-recovery-20261212/inventory-final/combined_manifest.csv --input outputs/case3-recovery-20261212/raw --output outputs/case3-recovery-20261212/prepared --prepare-only
python case3_recovery/export_manual_cases.py --inventory outputs/case3-recovery-20261212/inventory-final/inventory.json --prepared outputs/case3-recovery-20261212/prepared --output outputs/case3-recovery-20261212/manual
```

Hai bước tải GitHub dùng `GH_TOKEN` hoặc `GITHUB_TOKEN` trong shell; không dùng `CF_AIG_TOKEN`.
Sync dùng HTTPS Range và kiểm tra CRC từng member. Không tuyên bố đã xác minh checksum toàn ZIP khi tải chọn lọc.
`--full-download` xác minh SHA256 cả ZIP; `--snapshots` tải cả source archive thay vì chỉ lấy file cần thiết.
Artifact cùng tên từ nhiều lần retry được thử theo phiên bản mới nhất, chỉ dùng bản khớp đầy đủ instance/target/commit/rank. Receipt ghi artifact ID và digest.
Locators đúng run/shard trong manifest được ưu tiên trước bản local lịch sử có graph khác; mọi bản sao vẫn giữ trong provenance.

## Tiếp tục checkpoint và gộp các batch

`finish_review.py` đọc checkpoint từng issue, chạy các issue còn thiếu, lỗi hoặc khác ngưỡng hop đang yêu cầu, dùng cache response hợp lệ, rồi xác minh path cuối. Mặc định `--min-hops 1`; chỉ định `--min-hops 2` để tái kiểm tra snapshot cũ. Các issue không có incoming path được tái sử dụng vì không bị ảnh hưởng bởi ngưỡng hop. Với batch bổ sung ngày 14/12:

```powershell
python case3_recovery/finish_review.py --manifest outputs/case3-recovery-20261214/new_manifest.csv --input outputs/navigation-local-20261210/raw --output outputs/case3-recovery-20261214/review --workers 8
```

Khi các batch có `run_finished.json` với `status=COMPLETE`, gộp và xuất dữ liệu:

```powershell
python case3_recovery/summarize_reviews.py --reviews outputs/case3-recovery-20261212/review outputs/case3-recovery-20261214/review --output outputs/case3-recovery-20261214/combined
```

Bước gộp kiểm tra coverage review từng candidate và xác minh path/source trước khi xuất. `selected_production_auxiliary.jsonl` chứa path production; `selected_teacher_test_or_unranked.jsonl` chứa path test/unranked. Cả hai vẫn là oracle-derived auxiliary data. `rejected_or_manual_cases.jsonl` giữ lý do từ LLM; `MANUAL_CHECK_RESULTS.md` liên kết các case đại diện và packet cần manual check.

## Đọc kết quả

- `inventory-final/inventory_summary.json`: tổng số, overlap và trạng thái raw. `inventory.json` giữ provenance; `combined_manifest.csv` là danh sách chạy thống nhất.
- `prepared/summary.json`: phân bố path và trạng thái xử lý thật. Không phải số LLM accept.
- `manual/MANUAL_CASES.md`: 9 case đại diện; mỗi file kèm issue đầy đủ, Top-10, source đúng commit, path mẫu và giả thuyết kiểm tra.
- Mỗi issue có `candidates.jsonl` và `issue_context.json`. Khi gọi LLM có thêm `reviews.jsonl`, `accepted.json`, `final_decisions.json`.
- `review/results.json`, `manual_review.csv`, `issues/*.json`: kết quả cuối cùng; `selected` có path, số hop, evidence từng cạnh và GitHub links đúng commit.
- `no_incoming_path` / `no_path_at_min_hops`: graph hiện tại không có path đủ dài; không gán tự động là noise hoặc lỗi model.

## Kiểm tra

```powershell
python -m unittest discover -s case3_recovery -p 'test_*.py' -v
python -m unittest discover -s tests -p test_et1_single_root_paths.py -v
python -m unittest discover -s tests -p test_master_navigation_v2.py -v
```

Kiểm tra cycle, pruning/cạnh thật, mock LLM pipeline, Cloudflare stored-key header/cache/auth errors, range reads, source blob integrity và hồi quy parser link. Parser hiện bỏ HTML comments để template `resolves: #1234` không tạo nhãn sai cho crawl mới. Không sửa ngầm nhãn artifact cũ.
