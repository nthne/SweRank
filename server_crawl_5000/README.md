# Crawl 5.000 repo trên Windows bằng VS Code

Folder này chứa **đúng 5.000 repo Python công khai mới**, không giao với 6.107 tên repo / 3.441 GitHub ID đã có trong manifests, danh sách dự phòng, inventory và metadata crawl tại thời điểm đóng băng. Đã đối chiếu 778 file nguồn; không giao benchmark exclusions. Các bản sao worktree và thư mục validation bị khóa được bỏ qua; dữ liệu gốc và snapshot danh sách trước đó vẫn được đối chiếu.

- Danh sách để crawl: [`repositories.txt`](repositories.txt).
- Link GitHub: [`repository_urls.txt`](repository_urls.txt).
- Metadata từng repo, gồm stable ID: [`candidate_metadata.json`](candidate_metadata.json).
- Bằng chứng số lượng, không trùng và checksum: [`validation.json`](validation.json).
- Snapshot danh sách cũ: [`prior_repositories.json`](prior_repositories.json).
- Truy vấn GitHub thực tế: [`discovery_audit.json`](discovery_audit.json).

Discovery hoàn tất ngày 10/12/2026 (Asia/Bangkok), gồm 64 truy vấn; repo có 909–1.685 stars tại lúc tìm. Đây là **danh sách ứng viên**; chưa chạy crawl 5.000 repo trên máy hiện tại, và không bảo đảm repo nào cũng có issue đủ tiêu chuẩn.

## Chuẩn bị một lần trên server Windows

Cần Git for Windows, Python **3.11**, VS Code và kết nối tới GitHub/Hugging Face. Collector hiện tại dùng CPU; bộ cài không yêu cầu CUDA. Đặt repo ở đường dẫn ngắn, ví dụ `D:\SweRank`, để giảm lỗi đường dẫn Windows.

Mở terminal **PowerShell** trong VS Code, tại thư mục gốc repo:

```powershell
git switch main
git pull --ff-only origin main
powershell -ExecutionPolicy Bypass -File server_crawl_5000/setup.ps1
```

Nếu chưa clone repo:

```powershell
git clone https://github.com/nthne/SweRank.git D:\SweRank
cd D:\SweRank
code .
```

Sửa file `.env` ở **gốc repo**, điền GitHub token của bạn vào `GITHUB_TOKEN=`. Token chỉ ở server hoặc biến môi trường; `.env` được Git bỏ qua. Giữ request interval mặc định 4 giây.

Git dùng thông tin đăng nhập riêng để push. Nếu chưa cấu hình author, chạy hai lệnh sau với thông tin của bạn:

```powershell
git config user.name "Ten cua ban"
git config user.email "email-cua-ban"
```

Kiểm tra trước khi treo máy:

```powershell
powershell -ExecutionPolicy Bypass -File server_crawl_5000/run.ps1 --check-only
```

Lệnh này kiểm checksum của toàn bộ input, kiểm tra Python/thư viện và dùng `git push --dry-run` để kiểm quyền push **main**. Nếu Git mở đăng nhập, đăng nhập tài khoản có quyền push `nthne/SweRank`. Chỉ bắt đầu treo máy sau khi thấy `Preflight passed`. Nếu Python launcher không có lệnh `py`, có thể chỉ đường dẫn Python 3.11 cho setup bằng `-Python "C:\duong-dan\python.exe"`.

## Chạy và resume

```powershell
powershell -ExecutionPolicy Bypass -File server_crawl_5000/run.ps1
```

Giữ terminal và VS Code mở. Wrapper yêu cầu Windows không sleep trong lúc lệnh đang chạy; màn hình vẫn có thể tắt. Sau mất điện, reboot, đóng terminal hoặc Ctrl+C, mở lại và chạy **đúng lệnh trên** để resume. Không sửa input/config hoặc cập nhật code collector khi đang chạy một batch.

Luồng tự động:

1. Kiểm input, thư viện, quyền Git và khóa chống hai runner trùng nhau.
2. Tạo 20 shard cố định, chạy tuần tự để dùng chung một GitHub token ổn định. Không dừng sớm ở mục tiêu 1.000 selected issues; runner xử lý hết 5.000 repo trong phạm vi cấu hình.
3. Thu PR/issue, lưu checkpoint, checkout đúng commit, tạo source snapshot, graph, embedding/ranking và raw paths.
4. Mỗi attempt tối đa 2 giờ, sau đó resume từ cache/checkpoint. Nếu một shard không tiến triển qua 5 attempts thì chuyển sang shard khác và giữ lỗi trong kết quả.
5. Chạy **inventory → select → report → inventory có selected**. Chỉ ghi `COMPLETE` khi tất cả repo được xử lý đúng GitHub ID, đủ shard, không còn evaluation pending hay integrity errors.
6. Nén kết quả thành các phần tối đa **48 MiB**, có SHA256 để kiểm tra khi khôi phục.
7. Tự commit/push từng phần vào **`main`**, trong `server_crawl_5000/runs/<run-id>/`. File `publication.json` với `status=READY` chỉ xuất hiện sau khi toàn bộ phần dữ liệu và báo cáo đã push xong.

Quy trình giữ nguyên protocol hiện có: model revision `745d2a06103a66d3cfa600aa52fc0d3523010daa`, token budget 2.048, raw depth 8, chọn production paths 1–4 hops, tối đa 200 eligible PRs và 10 accepted unique issues/repo. Đây là phạm vi hữu hạn, không phải toàn bộ lịch sử PR. Corpus vượt 15.000 production functions vẫn theo chính sách quarantine của pipeline; dữ liệu gốc được giữ lại. Label hiện tại là structural proxy, chưa phải causal ground truth đã kiểm chứng.

## File lưu ở đâu

Trên server, mọi checkpoint và cache nằm trong **`server_crawl_5000/runtime/`**, được Git bỏ qua:

```text
runtime/
  state.json              # Run ID, vị trí export, commit đã push
  pipeline.log            # Log đầy đủ
  raw/master-shard-*/     # Raw records, snapshots, graph, ranking, paths
  selected/               # Dataset được chọn + features/teacher labels
  report/summary.json     # Tổng kết pipeline
  inventory/              # Danh sách repo đã crawl, số issue, pending...
  exports/                # Bản nén chuẩn bị push; giữ nguyên nếu mạng lỗi
  publisher/              # Git worktree chuyên push kết quả
```

Trên `main`, mỗi lần xuất có folder riêng `server_crawl_5000/runs/<run-id>/` chứa:

- `summary.json`, `run_status.json`, `selection_summary.json` để xem nhanh.
- `selected_issues.csv`, `repository_inventory.csv` để mở trong VS Code/Excel.
- `archive.json` và `dataset.tar.gz.part00001`, `part00002`, ... chứa raw records, PR audit, graph/ranking/paths, source snapshots, selected dataset, features/labels, inventory và report.
- `publication.json` để xác nhận việc chuyển dữ liệu đã xong.

Chỉ các cache có thể dựng lại (`embedding_cache`, `graph_cache`, `source_cache`, `pr_pages`) bị bỏ khỏi archive; bản cache gốc vẫn nằm ở server để resume. Model, môi trường Python và token không được đưa vào export. Các phần archive dùng Git binary để tránh đổi byte khi checkout Windows.

Việc chia 48 MiB giúp mỗi file nằm dưới giới hạn file thông thường của GitHub; tổng dữ liệu của 5.000 repo vẫn có thể lớn. Xem `archive.json` để biết kích thước thực. GitHub [giới hạn file 100 MiB và khuyến nghị giữ repo nhỏ](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github); nếu GitHub từ chối upload, dữ liệu/export vẫn được giữ nguyên ở server để xử lý và chạy lại bước push.

## Lấy kết quả về máy của bạn

Tại repo trên máy cá nhân:

```powershell
git switch main
git pull --ff-only origin main
Get-ChildItem server_crawl_5000/runs -Directory
```

Mở folder run mới nhất trong VS Code, xem `run_status.json`, `summary.json` và CSV. `publication.json: READY` xác nhận upload xong; `run_status.json: COMPLETE` xác nhận xử lý xong. Nếu run là `PARTIAL`/`FAILED`, báo cáo và dữ liệu đã thu vẫn được push, và script trả exit code 2 để tránh báo thành công giả.

Để lấy toàn bộ nội dung archive, thay `<run-id>` bằng tên folder vừa pull:

```powershell
python server_crawl_5000/sync_results.py --restore server_crawl_5000/runs/<run-id> --output outputs/school-5000-restored
```

Lệnh restore chỉ cần Python standard library; không cần tải model trên máy cá nhân. Nó kiểm SHA256 mọi phần trước khi giải nén. Thư mục `--output` phải chưa tồn tại.

## Nếu lỗi hoặc cần xuất checkpoint sớm

Git/mạng lỗi sau khi đóng gói: đăng nhập Git hoặc sửa mạng rồi chạy lại **chỉ bước push**, không crawl lại:

```powershell
powershell -ExecutionPolicy Bypass -File server_crawl_5000/run.ps1 --publish-only
```

Muốn xuất và push dữ liệu đang có trước khi crawl xong:

```powershell
powershell -ExecutionPolicy Bypass -File server_crawl_5000/run.ps1 --finalize-only
```

Lần resume sau tạo bản xuất mới, giữ bản đã push trước đó. Publisher tự fetch/rebase trước push trong worktree riêng, không stage các file đang sửa ở checkout gốc, không force push. Nếu có conflict thật trong folder publication, script dừng và giữ worktree để xử lý.

Có thể điều chỉnh thời gian mỗi attempt và khoảng chờ mà không đổi protocol dữ liệu:

```powershell
powershell -ExecutionPolicy Bypass -File server_crawl_5000/run.ps1 --chunk-seconds 14400 --retry-seconds 300 --max-stalls 5
```

Thời gian thực tế phụ thuộc API rate limit, CPU, dung lượng repo và số issue đạt điều kiện; danh sách 5.000 repo có thể cần chạy nhiều ngày. Theo dõi log ngay trong terminal hoặc mở `server_crawl_5000/runtime/pipeline.log`.

## Kiểm chứng bộ chạy

Đã kiểm trên Windows/Python 3.11: checksum toàn bộ 5.000 repo, PowerShell syntax, import các thư viện thực tế, GitHub API và `git push --dry-run` tới `nthne/SweRank:main`. Các test offline bao gồm luồng inventory/select/report từ raw fixture, chia/khôi phục archive, dữ liệu hỏng, timeout, checkpoint progress, khóa runner, push bị gián đoạn và commit đồng thời trên main. Test Git sử dụng repo tạm cục bộ, không tải dữ liệu crawl thử lên GitHub.

```powershell
python -m unittest discover -s tests -p test_server_crawl_5000.py -v
```
