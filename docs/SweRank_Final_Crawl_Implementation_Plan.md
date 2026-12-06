# SweRank — Kế hoạch hoàn thiện Master Navigation Dataset và merge main

**Cập nhật vận hành:** 06/12/2026 (Asia/Bangkok)

**Repository:** https://github.com/nthne/SweRank
**Mục đích:** Tài liệu triển khai, nghiệm thu và handover cho developer/coding agent. Các hạng mục đã chạy có checklist và bằng chứng ở mục 0; phần full expansion vẫn là kế hoạch. Selection chính thức là 1–4 hops, thay thế mục tiêu multi-hop 2–4 của tài liệu resume cũ.

## 0. Trạng thái triển khai và vận hành — 06/12/2026

Đã triển khai code cho inventory/reconcile, backlog-only, selection atomic 1–4 hops, progress/report, discovery partitioned, unique quota, CLI điều phối, per-shard selection + global index aggregation, baseline cross-batch và manual workflows. Hướng dẫn thực tế nằm trong [CRAWL_NAVIGATION_GUIDE.md](CRAWL_NAVIGATION_GUIDE.md).

- [x] Có unit/integration tests cho backlog, inventory, selection, discovery, pilot và pipeline; 107 tests local pass, compileall pass.
- [x] `actionlint` pass cho workflows và composite actions mới/cập nhật.
- [x] Smoke selection/report trên shard raw lưu sẵn: 21 raw, 10 evaluated, 11 pending; 2 selected issues, 8 paths, 2 informative issues; hash của 94 file raw không đổi.
- [x] Restore đủ 20 primary shards trên Actions; identity reconciliation xác nhận backlog ban đầu 301. Đã đối chiếu checksum khi tải và bảo toàn artifacts cũ.
- [x] Replay embedding thật trên frozen issue/model pass: [run 47575681570](https://github.com/nthne/SweRank/actions/runs/47575681570), sai lệch score tối đa `1.0337680578231812e-07` (ngưỡng `1e-5`).
- [x] CI remote Python 3.11 pass: [run 47646649405](https://github.com/nthne/SweRank/actions/runs/47646649405), commit `f66355215d8ee851834ab9f72c2ae525b80421a2` (107 tests).
- [x] Đánh giá xong 301 backlog issues; [run 47635033260](https://github.com/nthne/SweRank/actions/runs/47635033260) SUCCESS, report đủ 20 shards, pending 0, không có integrity errors.
- [x] [Discovery 47645773005](https://github.com/nthne/SweRank/actions/runs/47645773005): 1.000 repo + 400 reserve, đủ 1.400 stable IDs không giao benchmark/assignment cũ. [Pilot 47646650264](https://github.com/nthne/SweRank/actions/runs/47646650264): 20 repo completed scope, 12 accepted/evaluated issues, 1 selected và informative issue; đã review yield thấp.
- [x] [PR #4](https://github.com/nthne/SweRank/pull/4) merged vào main `da72ffb97ecb760935527ad2c947c182c0b4ad8e`; verified expected head `511b0dedbe321ff8563e975d3d60035f4bba58d9`, protocol tag `navigation-selected-v1.0.0` trỏ cùng merge commit.
- [ ] Full expansion đến 1.000 validated selected issues; đây là giai đoạn sau discovery/pilot, chưa được nghiệm thu.

Đã tải, kiểm checksum và reconcile đủ 20 compact indexes của [47542767490](https://github.com/nthne/SweRank/actions/runs/47542767490), rồi tiếp tục shard 12 qua [47574883178](https://github.com/nthne/SweRank/actions/runs/47574883178) và [47635033260](https://github.com/nthne/SweRank/actions/runs/47635033260). Report cuối: **1.628 evaluated / 1.628 retained raw, 0 pending, 201 selected issues, 349 selected paths, 164 informative issues; 0 integrity errors, 0 benchmark overlap, 0 duplicate identities**. 301 identities mới đã được evaluate; toàn bộ 1.327 evaluations lịch sử được giữ lại đều không đổi identity, case, target rank, path counts, hop counts và canonical. Raw/provenance nằm tại các run sở hữu artifact: shard 12 từ `47635033260`, các shard còn lại từ `47542767490`.

Backlog đã COMPLETE trong phạm vi evaluation. `summary.status=PARTIAL` vẫn phản ánh collection lịch sử chưa scan hết phạm vi; backlog mode không giả lập collection completion. Discovery chỉ mở sau khi kiểm đủ shard, pending 0 và integrity 0. [Discovery 47645773005](https://github.com/nthne/SweRank/actions/runs/47645773005) đã COMPLETE và freeze đủ 1.000 candidates + 400 reserve, checksum đã đối chiếu. Candidate names/URLs, metadata, exclusions và inventory nằm trong `manifests/navigation-expansion-001/`.

Graph CPU là bottleneck của DeerFlow; lượt scoped cuối quan sát khoảng 97 phút ở graph và 10 phút embedding, sampled embedding cache hit rate 99,18%. Đây là heartbeat sampling, không phải profiler toàn bộ. Heartbeat giữ cache, tránh đọc lại toàn PR patch audit; pilot mới có số đo disk. Chỉ retry tự động các phép đọc lỗi mạng; mutation/dispatch giữ checkpoint và run ID cụ thể.

Exclusion theo stable repository ID phát hiện 14 evaluations lịch sử của `567-labs/instructor` (alias benchmark `instructor-ai/instructor`, ID `653589102`), gồm 1 canonical selected. Raw lịch sử vẫn giữ nguyên; 14 issues này được loại khỏi dataset hiện tại. Vì vậy baseline hợp lệ sau exclusion là 1.327 evaluations cũ + 301 backlog = **1.628 issues**, không phải 1.642. Report cuối phải ghi riêng 14 exclusions và chứng minh 1.327 evaluations còn lại không đổi.

Evidence local: `outputs/navigation-all-checks.log`, `outputs/navigation-real-smoke.log`, `outputs/navigation-final-validation-v2/`, `outputs/navigation-ops/operations-state.json` và các compact indexes/receipts trong `outputs/navigation-ops/`. Tests local dùng Python 3.14; Actions dùng Python 3.11 và frozen dependencies/model. Integration branch `integration/navigation-final-20261205` ở worktree riêng; file người dùng `audit_results/latest/review_queue.csv` không được đưa vào commit. Bộ điều phối đã dừng để review pilot yield; review độc lập và kiểm dữ liệu hoàn tất trước bước final CI/merge.

### Kết quả pilot đã review

Pilot đủ 20 repo, kiểm tra 76 merged PR có closing-keyword linkage trong phạm vi hữu hạn; 5 repo tạo 12 issues, 15 repo không có issue đủ điều kiện. Mỗi repo tối đa 6 issues, thấp hơn cap 10. Có 1 selected path/issue và 1 informative issue mới; giữ nguyên toàn bộ 1.628 evaluations trước pilot. Global sau pilot: **1.640 raw/evaluated, 202 selected, 350 selected paths, 165 informative, pending 0; integrity/benchmark overlap/duplicates đều 0**.

Ngưỡng 20 accepted issues trong helper là trigger yêu cầu review, không phải điều kiện 20–50 repo của kế hoạch. Review giữ nguyên quality gates và nghiệm thu pilot quan sát, ghi `COMPLETE_WITH_LOW_YIELD_REVIEWED`; chưa nghiệm thu khả năng scale. Yield 0,6 accepted/repo và 1/12 selected cho thấy kích thước repo nhỏ + open issue count chưa dự đoán được merged issue-linked single-function fixes. Cần điều chỉnh sampling dựa trên hoạt động PR/linkage và đo tiếp trước full expansion; không ngoại suy 10 issues/repo.

Evidence: `manifests/navigation-pilot-001/validation.json`, `metrics.json` và `manifests/navigation-operations/validation.json`. Đã tải và kiểm checksum selected snapshot, graph/rank/path; features không chứa target/teacher labels. Raw pilot ZIP tổng 5.999.897 bytes, selected ZIP 148.560 bytes. Metrics cache/stage là heartbeat sampling; số đo disk là toàn filesystem runner, gồm môi trường cài sẵn.

### Main, protocol tag và kiểm chứng sau merge

- [PR #4](https://github.com/nthne/SweRank/pull/4) merge SHA `da72ffb97ecb760935527ad2c947c182c0b4ad8e`, expected implementation head `511b0dedbe321ff8563e975d3d60035f4bba58d9`; không force push.
- Final integration CI [47664607849](https://github.com/nthne/SweRank/actions/runs/47664607849) và PR CI [47664614259](https://github.com/nthne/SweRank/actions/runs/47664614259) pass (107 tests).
- Published tag [`navigation-selected-v1.0.0`](https://github.com/nthne/SweRank/releases/tag/navigation-selected-v1.0.0) trỏ merge SHA trên.
- Pilot checkpoint chạy lại từ main: [47664803843](https://github.com/nthne/SweRank/actions/runs/47664803843), SUCCESS. Cả 1.640 frozen identities/rows/results/selection records không đổi, thêm 0 identities; global vẫn 202 selected / 350 paths / 165 informative, pending/integrity/overlap 0.
- `manifests/navigation-pilot-001/main-parity.json` là proof sau merge. Rollback/re-run và baseline cho discovery tiếp theo xem guide; full expansion đến 1.000 selected vẫn chưa chạy.

## 1. Mục tiêu và phạm vi

- [x] Ưu tiên đánh giá 301 raw issues còn tồn đọng; không thu thập PR/repo mới trong giai đoạn này.
- [x] Hoàn thiện, kiểm thử và tích hợp pipeline `raw → selected → reports`.
- [x] Xuất inventory repo đã kiểm tra, repo crawl một phần, repo đã hoàn tất phạm vi và backlog từng issue.
- [x] Chuẩn bị khoảng 1.000 repository mới, thực tế và không giao với benchmark hoặc repo đã xử lý. Có danh sách dự phòng nếu yield thấp.
- [ ] Crawl khoảng 10 unique single-root issues hợp lệ/repo mới, hướng tới 10.000 raw issues toàn dataset; dừng khi đủ 1.000 unique selected issues đã kiểm tra.
- [x] Hợp nhất code cuối cùng qua pull request vào `main` sau kiểm thử; cập nhật tài liệu vận hành và reproducibility.

### 1.1. Định nghĩa selection chính thức

Một sample là một cặp (GitHub repository ID, issue number), không phải một path. Một issue có thể có nhiều PR/path nhưng chỉ đếm một lần vào mục tiêu. Ground truth là một existing modified production function trong PR đã merge, liên kết issue bằng closing keyword. Không dùng LLM để lọc target, không dùng BM25. Đây là structural proxy, chưa phải causal ground truth.

Với target T, entry E, ranking R (1 là tốt nhất), path P:

- `1 <= hops(P) <= 4`, tương đương 2–5 nodes, không lặp node.
- Mọi edge có thật trong static production graph, chiều entry → target.
- `1 <= R(E) <= 10`.
- Case 1: `R(E) < R(T) <= 10`.
- Case 2: `R(T) > 10`, entry có đường đến target trong tối đa 4 hops.
- Case 3, target missing, 0-hop, test-only, outside-top-10 entry: vẫn bảo toàn raw, không tính selected.
- Enumeration phải hoàn tất; kiểm tra graph, ranking, identity, snapshot và checksum.
- Giữ tất cả eligible paths; canonical chọn entry rank tốt nhất, rồi hop nhỏ nhất, rồi node sequence/path ID ổn định. Không cố kéo dài path để đáp ứng số hop. Nếu cần view shortest-only, xuất riêng, không đánh đồng với selection hiện tại.
- Tách `selected_unique_issues` (coverage) khỏi `informative_training_issues` (ít nhất một state có positive và negative candidate). Không gọi tất cả selected là training-ready đã xác minh.

### 1.2. Kế hoạch số lượng

Tỷ lệ quan sát 164/1.341 = 12,23% trên evaluated issues. 10.000 evaluated issues ở tỷ lệ này cho kỳ vọng khoảng 1.223 selected, không đảm bảo. 10.000 raw issues có thể cho ít evaluated hơn. Mục tiêu 10 issue/repo áp dụng cho repo mới, không cắt hồi tố dữ liệu cũ.

Baseline lịch sử 1.642 raw cần thêm 8.358 để đạt 10.000; sau khi loại 14 benchmark identities, retained baseline là 1.628 và cần thêm khoảng 8.372. Với 10 issue/repo là khoảng 838 repo **đạt đủ yield**; 1.000 candidate repo là lô khởi đầu, không đồng nghĩa 1.000 repo đều có đủ 10 issue. Nên mở rộng từng batch dựa trên accepted/evaluated/selected thực tế, không hạ quality gate chỉ để đạt quota.

## 2. Baseline đã kiểm chứng và nguồn dữ liệu

Report trực tiếp từ workflow [47298393186](https://github.com/nthne/SweRank/actions/runs/47298393186), artifact `master-quality-report` ID `15890947354`. Đã đọc `summary.json` và `unique_issues.jsonl` trong ZIP report.

| Metric | Baseline |
|---|---:|
| Unique raw issues | 1.642 |
| Unique evaluated issues | 1.341 |
| Chênh lệch raw − evaluated | 301 |
| Canonical selected issues (1–4 hops) | 164 |
| Multi-hop theo protocol cũ | 61 |
| Case 1 / 2 / 3 | 1.038 / 68 / 235 |
| Selected Case 1 / 2 | 96 / 68 |
| Canonical 1 / 2 / 3 / 4 hops | 123 / 25 / 12 / 4 |
| Raw paths 0–8 hops | 14.542 |
| Repos có raw issue | 175 |
| Repo reports | 407 (230 no_single_root_issue, 161 eligible, 16 partial_collection) |
| PR đã kiểm tra | 11.250 |
| Restored / new evaluations | 871 / 470 |
| Shards timed out / completed toàn phạm vi | 20 / 0 |
| Recorded processing errors / deferred shards | 0 / 0 |
| Verified causal ground truth / verified text history | 0 / 0 |

**301 là chênh lệch của report, chưa phải danh sách identity đã kiểm chứng.** Phải phục hồi raw và tính set difference, rà cả invalid results, duplicate PR variants và exclusions mới. Không lấy một danh sách 301 ngẫu nhiên hoặc cam kết đánh giá thành công đúng 301 nếu dữ liệu có lỗi. Report chưa xác nhận checksum của mọi artifact trong lượt viết tài liệu này. 164 là số canonical trong report; selection materialization và kiểm tra toàn bộ path có thể phát hiện sai khác.

### 2.1. Git branches và commit đã biết

| Branch/commit | Vai trò |
|---|---|
| `main` — `c36c8c108973671fb4bee242beea1362feef6898` | Main tại lần kiểm tra trước |
| `crawl/resume-tracked` — `7c181312a63e945b0aef18e4b04aa5fc5731b395` | Resume, cache, progress |
| `d0bcd912df883673e58655577a7fa7f5d565be9a` | Commit thực sự chạy workflow 47298393186 |
| `feature/navigation-selected-view` — `105ee78ce8c26cf53d5884c353504a832a340402` | Chứa crawler mới và selection script |

Lần compare trước, selection branch ahead main 64 commits, behind 0. Recheck trước mọi merge; không force push. Tạo integration branch từ selection branch hoặc cập nhật theo main nếu có thay đổi mới. Review các workflow thử nghiệm cũ để tránh tự động chạy crawl khi merge.

### 2.2. Checkpoints

- Primary: `47298393186` (20 final shard artifacts, master-input và quality report).
- Secondary recovery: `47183827312`, `47140566618` (2048-token protocol tương thích nếu model/graph/config match).
- Smoke/checkpoint: `47295127823`; chỉ dùng nếu cần và provenance hợp lệ.
- `47122113461`: 8192-token experiment, giữ riêng.
- `47084385995`: legacy collector, giữ riêng, không cộng trực tiếp vào primary dataset.
- Kiểm tra artifact hết hạn, đủ shard, checksum, commit/model revision, input candidate digest. Artifact connector giới hạn khoảng 512 MiB; dùng GitHub Actions runner hoặc `gh run download` trên máy có đủ dung lượng, không bỏ qua các shard lớn.
- Không xóa artifact cũ; retention 90 ngày không phải lưu trữ dài hạn. Sao lưu immutable raw vào storage có kiểm soát truy cập trước khi hết hạn.

## 3. Giai đoạn A — Khôi phục và xử lý backlog trước

### A1. Restore

Dùng frozen `master-input` của 47298393186; không rediscover hoặc thay đổi thứ tự candidate trong backlog run. Giữ `max-issues-per-repo=100` và config tương thích khi restore dữ liệu cũ (cap 10 chỉ dành cho phase expansion). Sử dụng `navigation_resume.py`, `.github/actions/restore-navigation/action.yml` đã có. Chỉ cần primary run mới nhất nếu toàn bộ shard hợp lệ; fallback từng shard thiếu/hỏng sang nguồn tương thích, không tải lại ba nguồn vô điều kiện.

Ví dụ lấy dữ liệu local (GitHub CLI đã đăng nhập bằng cơ chế chính thức, không đưa secret vào command history/log):

```bash
git clone https://github.com/nthne/SweRank.git
cd SweRank
git fetch origin
git switch -c integration/navigation-final origin/feature/navigation-selected-view
gh run download 47298393186 -R nthne/SweRank -n master-input -D work/frozen
gh run download 47298393186 -R nthne/SweRank -p 'master-shard-*' -D dataset/raw
```

`gh run download` tạo thư mục theo artifact nếu tải nhiều artifact; kiểm tra thực tế `dataset/raw/master-shard-N/config.json`. Không giải nén nhiều shard chồng lên nhau.

### A2. Backlog inventory (đã triển khai code; chờ nghiệm thu full run)

Thêm `src/collect/build_repository_inventory.py` và tests. Đọc `repository.json`, `collection.json`, `collection_progress.json`, `pr_audit.jsonl`, orphan `issue.json`, `result.json`, `complete.json`, error markers; không dùng tên folder như ID duy nhất. Ưu tiên row của PR merge sớm nhất trong tập hợp đã thu thập (hoặc frozen row đã được chấp nhận theo policy hiện tại; ghi provenance khi khác). Xác minh `navigation_resume.validate_result`; tính theo stable identity.

```python
# Quy tắc reconcile đã triển khai và kiểm thử trong build_repository_inventory.py
raw = union_valid_collection_rows_and_audit_rows_and_orphans()
raw = exclude_benchmark_repos(raw)
canonical_rows = resolve_duplicate_prs(raw)
evaluated = {identity(r) for r in canonical_rows if valid_result_for(r)}
pending = [r for r in canonical_rows if identity(r) not in evaluated]
assert len(canonical_rows) == len(evaluated) + len(pending)
```

Xuất `pending_issues.jsonl` (row đầy đủ, shard, reason, instance ID, repo ID, issue number, base SHA, PR, target, artifact path); `backlog_baseline.json` với identity digest; `inventory.csv` với repo ID/name/URL, số raw/evaluated/selected, PR inspected, collection status, evaluation status, shard/provenance; `completed_repositories.txt`, `partial_repositories.txt`, `inspected_repositories.txt`, `repos_with_issues.txt`, `no_eligible_repositories.txt`, `unstarted_repositories.txt`. Phân biệt hoàn tất phạm vi crawl hữu hạn với đã crawl toàn bộ lịch sử repo. Repo được kiểm tra nhưng không có issue cũng phải xuất hiện.

### A3. Collector backlog-only (đã triển khai và nghiệm thu 301 evaluations)

Sửa `master_navigation_v2.py` thêm `--backlog-only` (không làm thay đổi CONFIG_KEYS dùng để kiểm tra protocol). Nên tách `evaluate_issue()` khỏi vòng repo để dùng chung. Chế độ này phải:

1. Duyệt tất cả repo có checkpoint đã restore, không phụ thuộc repo đứng đầu candidate list.
2. Dùng rows trong cả collection hoàn chỉnh/lẫn partial collection. Không gọi `repo_collect`, không tìm PR mới, không scan search API. Không đánh dấu collection đã hoàn tất nếu mới hoàn thành evaluation backlog.
3. Chỉ xử lý canonical pending instances; bỏ qua kết quả hợp lệ, retry invalid/missing. Không đổi query, target, base SHA, hoặc model revision.
4. Dùng snapshot/cache có sẵn; nếu snapshot chưa có, checkout đúng base SHA và lưu checksum. Nếu không thể lấy SHA, ghi blocker; không thay bằng HEAD.
5. Giữ 2048-token cap và normalized float32 embedding; raw query/source không truncate. Giữ cache SQLite theo input + model config; không đổi model trong cùng protocol.
6. Ghi atomic checkpoint sau từng issue, preserve partial embedding batch; kiểm tra snapshot, graph, ranks và raw path enumeration trước khi đánh dấu evaluated.
7. Theo dõi `backlog_initial`, `backlog_completed`, `backlog_remaining`, `backlog_failed` và lỗi theo identity; heartbeat mỗi ~5 phút.
8. Nếu hết time budget, lưu artifact trước, trạng thái `PARTIAL`; nếu lỗi thực sự `FAILED`; nếu tất cả pending đã resolved `BACKLOG_COMPLETE`. Không dùng `shard_complete.json` để giả vờ collection toàn phạm vi đã xong.

Pseudocode:

```python
for repo_dir in restored_repositories:
    rows = reconcile_saved_rows(repo_dir)
    for row in canonical_rows(rows):
        if validate_result(issue_dir(row), tokens=2048)[0]:
            continue
        evaluate_issue(row, existing_cache, frozen_model)
        persist_and_validate_result()
        publish_progress()
write_backlog_status()
```

Tối ưu: cache hiện đã tồn tại, cần đo hit/miss và wall time chứ không triển khai lại từ đầu. Reuse graph theo base SHA + extractor digest; cache snapshot đã validate; không giảm chất lượng graph vì tốc độ. Với CPU dùng batching an toàn hiện có; GPU nếu có thì benchmark parity và giữ protocol riêng nếu ranking thay đổi.

### A4. Chạy backlog

Tích hợp workflow mode `backlog` (hoặc workflow riêng manual-dispatch). Chỉ restore latest, dùng toàn bộ 20 shards, max-parallel phù hợp RAM/API/storage, chunk bounded, heartbeat, final artifact. Đặt `primary_run=47298393186`, input run cùng frozen candidate. Không rerun workflow cũ với default checkpoint cũ. Không phụ thuộc connector dispatch; có thể dùng UI Actions → Run workflow hoặc GitHub CLI sau khi mode được triển khai và workflow có mặt trên default branch.

**Interface đã triển khai; dispatch chỉ dùng sau khi branch/workflow đã được đưa lên GitHub:**

```bash
gh workflow run master-navigation-v2.yml -R nthne/SweRank \
  --ref integration/navigation-final \
  -f mode=backlog -f input_run=47298393186 \
  -f primary_run=47298393186
```

Nếu workflow chưa đăng ký trên default branch, dùng cơ chế CI được repository hỗ trợ hoặc chạy local từng shard. Không bấm rerun failed jobs để thay đổi input. Giữ nguyên latest raw artifacts.

### A5. Gate kết thúc backlog

- [x] Báo cáo identity-level baseline, không chỉ 301 theo phép trừ.
- [x] Tất cả backlog được đánh giá hoặc có failure record cụ thể và danh sách retry.
- [x] Không có PR mới được crawl trong backlog mode.
- [x] Các result cũ giữ nguyên; mọi thay đổi có provenance.
- [x] Báo cáo raw/evaluated/selected mới, counts Case 1/2/3, hops, selected paths, informative states.
- [x] Không tuyên bố backlog hoàn tất nếu còn retryable pending.

Evidence: `outputs/navigation-ops/backlog-validation.json` và artifact `master-quality-report` của run `47635033260`. Evaluated Case 1/2/3: **1.242 / 86 / 300**. Selected Case 1/2: **115 / 86**. Canonical hops 1/2/3/4: **150 / 34 / 13 / 4**; raw paths 0–8 hops: **17.453**. Graph extractor files không đổi so với commit primary `d0bcd912df883673e58655577a7fa7f5d565be9a`.

## 4. Giai đoạn B — Tích hợp selection và kiểm thử pipeline

Script `src/collect/select_navigation_dataset.py`, tests và `docs/SELECTED_NAVIGATION_DATASET.md` đã có trên commit `105ee78`. Cần review lại code và chạy lại tests trên phiên bản tích hợp; không coi báo cáo kiểm thử cũ là bằng chứng cho workflow mới.

### B1. Layout

```text
dataset/
  raw/
    master-shard-0/ ... master-shard-19/
      config.json
      exclusions.json
      repos/<owner__repo>/
        repository.json
        collection.json
        collection_progress.json
        pr_audit.jsonl
        pr_pages/
        source_cache/
        embedding_cache/vectors.sqlite3
        snapshots/<sha>.tar.gz
        issues/<instance_id>/
          issue.json
          snapshot.json
          graph.json
          ranking.json
          file_ranking.json
          paths.jsonl.gz
          result.json
          decision_features.json       # conditional, old multi-hop
          teacher_labels.json          # conditional, old multi-hop
  selected/
    selected_issues.csv
    selected_paths.jsonl
    canonical_paths.jsonl
    summary.json
    selection_errors.json
    ... copies of selected issue data and referenced snapshots ...
  reports/
  manifests/
```

`out/` trong collector hiện tại có thể giữ làm working root để restore không bị vỡ; khi publish đặt dưới `dataset/raw/` hoặc tên artifact raw có version rõ ràng. Không sửa/xóa raw để tạo selected. Giữ mọi raw path 0–8 hops, cả non-shortest, test-only và entry ngoài Top10. Snapshot lưu tracked tree bằng git archive (không phải lịch sử Git/submodule contents). Full ranking chỉ trong production corpus extractor nhận diện. Lưu cache SQLite, full issue text, PR metadata/diff, graph, ranks, links và flags.

### B2. Tích hợp

- Aggregate tải các final shard của đúng run; kiểm tra đủ shard hoặc báo thiếu; không đọc `selected/` như raw input.
- Chạy `master_navigation_report.py` và selector trên cùng raw root, validate config nhất quán, union exclusions, stable IDs; chọn canonical instance thống nhất giữa aggregate và selector.
- Selector cần ghi lỗi integrity và exit nonzero nếu lỗi không được xử lý; tránh copy dở rồi đếm selected, dùng staging + atomic publish; không overwrite selected snapshot cũ.
- Tái tạo decision features/teacher labels theo canonical 1–4 hops (bao gồm 1 hop), namespaced `selected_*`; không đưa target/teacher distance vào model input. Label 1: giảm shortest distance một bước; 0: unreachable trong production graph; null: reachable nhưng không shortest next hop. Chỉ là static graph proxy.
- Xuất report counts mới từ selection thực tế, không dùng riêng `multihop_eligible` cũ.
- Với artifact lớn, ưu tiên select trên từng shard tại runner đang có raw, rồi aggregate index/metadata và dedup global; tránh tải 20 shard lớn vào một runner hết disk. Nếu per-shard copies, bảo đảm canonical selection toàn cục và snapshot references hợp lệ. Không upload lặp raw data nếu không cần.
- Giữ selected folder/artifact độc lập để tải training subset; preserve full issue metadata và snapshot, all selected paths và per-issue copies.

Lệnh hiện có:

```bash
python src/collect/master_navigation_report.py \
  --root dataset/raw --output dataset/reports --expected-shards 20
python src/collect/select_navigation_dataset.py \
  --raw dataset/raw --selected dataset/selected --min-hops 1 --max-hops 4
```

### B3. Live progress

Bổ sung `canonical_selected`/`selected_1_4_hops` vào `navigation_progress.py` và progress artifact. Báo count unique (dedup cuối run), accepted raw, evaluated, pending, cache hits, embedding progress, errors. Không in credential. Giữ `multihop_eligible` cũ cho so sánh lịch sử, không dùng làm target mới.

### B4. Kiểm thử bắt buộc

```bash
python -m compileall -q src/collect
python -m unittest discover -s tests -p 'test_master_navigation_v2.py' -v
python -m unittest discover -s tests -p 'test_navigation_resume.py' -v
python -m unittest discover -s tests -p 'test_typed_call_graph.py' -v
python -m unittest discover -s tests -p 'test_et1_single_root_paths.py' -v
python -m unittest discover -s tests -p 'test_select_navigation_dataset.py' -v
# Backlog/inventory tests đã có
python -m unittest discover -s tests -p 'test_navigation_backlog.py' -v
python -m unittest discover -s tests -p 'test_repository_inventory.py' -v
```

| Test | Expected |
|---|---|
| Partial collection có pending rows | Đánh giá mà không gọi repo_collect |
| Completed valid result | Skip; raw không đổi |
| Corrupt gzip / checksum / wrong SHA | Retry hoặc reject có reason |
| Trùng repo ID/issue qua nhiều PR/shard | 1 unique issue; provenance |
| Case 1 target rank 1 | Không selected |
| Case 1 entry tốt hơn target, 1 hop | Selected |
| Case 2 target ngoài top10, 1–4 hops | Selected |
| Entry rank kém hơn target, test-only, cycle, 0/5 hops | Reject khỏi selected, giữ raw |
| Incomplete path enumeration | Không selected |
| Benchmark alias/ID match | Exclude hoặc fail closed |
| 8192 vs 2048 / model revision mismatch | Không gộp ranking |
| Timeout giữa embedding | Resume cache, giữ artifact |
| 10 unique issues/repo mới | Không đếm duplicate PR thành issue |
| Aggregate thiếu shard | Báo partial, không tuyên bố hoàn thành |

Smoke trên frozen issue + một partial repo có backlog. Chạy selection trên artifact thật (bao gồm shard lớn bằng runner/local CLI). So sánh count và canonical path với baseline report; nếu chênh lệch phải có reason. Verify file hashes raw trước/sau selection. Lưu test logs, smoke outputs, workflow URL, commit SHA; không giả lập kết quả pass.

## 5. Giai đoạn C — Inventory và danh sách khoảng 1.000 repo

### C1. Benchmark exclusion

Dùng `build_benchmark_exclusions.py` với pin revisions và union manifest cũ + mới. Sáu nguồn hiện có: SWE-bench, Lite, Verified, Multilingual, Multimodal và Loc-Bench V1 (`czlll/Loc-Bench_V1`). Report trước loại 233 repo; số mới có thể thay đổi. Kiểm tra thêm benchmark khác có liên quan đến kế hoạch đánh giá trước khi mở rộng; nếu không lấy được nguồn bắt buộc thì fail closed, không dùng danh sách thiếu. Chuẩn hóa repo name, canonical full_name, stable repository ID, alias/rename. Lưu benchmark source revisions, resolved repo IDs và checksum. Kiểm tra lại tại discovery, trước crawl, restore và aggregate.

### C2. Candidate discovery (đã triển khai code; chờ discovery thật)

Sửa `discover_navigation_repos.py` hoặc thêm `discover_navigation_batch.py`. Output khoảng 1.000 repo **thực tế** + optional reserve 300–500, không tự sinh link. Có audit từng GitHub search query, pagination, thời điểm, filters. GitHub Search chỉ trả tối đa 1.000 kết quả/query, cần chia partition disjoint theo star range; nếu còn >1000 chia theo created date/size. Kiểm soát search quota riêng, retry rate limit hợp lệ, không vượt API limits.

- Python, public, non-fork, non-archived, non-disabled, has_issues, stars >=100, size <=150000 KB (giữ default protocol).
- Exclude benchmark union và repo IDs/names đã kiểm tra. Repo partial chuyển về resume queue, không đánh dấu new. Loại trùng với candidate frozen cũ nếu repo đã được phân công cho batch khác; các repo frozen chưa bắt đầu có thể đưa vào expansion theo policy ghi rõ.
- Ưu tiên repo có lịch sử PR/issue đủ lớn, phân tầng stars và domain để đa dạng; đây là training sampling, không phải unbiased benchmark. Không dùng target rank tương lai để quyết định thu thập nếu muốn đánh giá unbiased.
- Xuất `candidate_repositories_1000.txt` dạng `owner/repo` (collector input), `candidate_repositories_1000_urls.txt` dạng `https://github.com/owner/repo`, CSV/JSONL metadata chứa stable ID, canonical name, URL, stars, size, language, partition, discovered_at; `reserve_repositories.txt`, `discovery_metadata.json`.
- Freeze danh sách và SHA256; không thay đổi danh sách giữa các lần resume của cùng batch.
- Chỉ công bố số repo thực sự thu được, không báo đã có 1.000 nếu API chưa trả đủ.

## 6. Giai đoạn D — Flow crawl khoảng 1.000 repo mới

### D1. Protocol

Tách `legacy/backlog` (cap 100, frozen) khỏi `expansion-001` (cap 10 unique accepted issues/repo). Không sửa config cũ hoặc cố restore cap 100 vào cap 10 như cùng một protocol. Có thể so sánh ranking nếu model/graph/token protocol giống nhau, nhưng aggregation cross-batch phải hiểu cap khác nhau và lưu provenance.

Hiện `repo_collect` dùng `len(rows)` để giới hạn, có thể đếm duplicate issue từ nhiều PR. Cần tính unique stable issue identities, kiểm tra giới hạn ngay khi thêm từng issue. Lưu audit tất cả PR inspected; khi đạt quota, ghi `quota_reached` thay vì `all_history_complete`. Giữ max PR 200 và page budget hữu hạn, report repo thiếu 10 issue, không bổ sung issue không đạt quality gate. Cần định nghĩa rõ canonical PR merge sớm nhất trong tập PR đã quan sát, không tuyên bố earliest trên toàn bộ lịch sử nếu chưa quét hết.

### D2. Sơ đồ chạy

```mermaid
flowchart TD
    A[Restore run 47298393186] --> B[Backlog-only evaluation]
    B --> C[Validate and materialize selected]
    C --> D[Inventory and benchmark union]
    D --> E[Discover and freeze ~1000 candidates]
    E --> F[Small pilot: 20-50 repos]
    F --> G{Quality and yield acceptable?}
    G -->|No| H[Fix and retest without changing labels silently]
    H --> F
    G -->|Yes| I[Batch crawl with 10 unique issues per repo]
    I --> J[Save raw and incremental checkpoints]
    J --> K[Evaluate graph ranking paths and select]
    K --> L[Global deduplicated report]
    L --> M{1000 validated selected issues?}
    M -->|No| N[Resume pending or next reserve batch]
    N --> I
    M -->|Yes| O[Stop discovery; preserve checkpoints and finalize]
```

### D3. Orchestration script (đã triển khai)

Thêm `src/collect/crawl_navigation.py` (hoặc shell wrapper + workflow) với subcommands:

```text
inventory --raw ROOT --output manifests/
backlog --raw ROOT --pending manifests/pending_issues.jsonl
select --raw ROOT --selected ROOT
discover --exclusions FILE --inventory FILE --count 1000 --output manifests/
crawl --candidates FILE --max-issues-per-repo 10 --shard-index N --shard-count 20
report --raw ROOT --selected ROOT --output reports/
```

Lệnh theo interface đã triển khai:

```bash
python src/collect/crawl_navigation.py inventory --raw dataset/raw --output dataset/manifests
python src/collect/crawl_navigation.py discover \
  --exclusions dataset/manifests/benchmark_exclusions.json \
  --inventory dataset/manifests/crawled_repositories.csv \
  --count 1000 --output dataset/manifests
python src/collect/crawl_navigation.py crawl \
  --candidates dataset/manifests/candidate_repositories_1000.txt \
  --exclusions dataset/manifests/benchmark_exclusions.json \
  --output dataset/raw-expansion/master-shard-0 --model-revision MODEL_REVISION \
  --max-issues-per-repo 10 --shard-index 0 --shard-count 20
```

Collector đã sửa quota theo unique issue identity, kiểm tra giới hạn ngay khi thêm từng issue và ghi `quota_reached`; cap 10 chỉ áp dụng cho run expansion mới. Dependencies CPU hiện dùng Python 3.11, torch 2.6.0, sentence-transformers 3.4.1, transformers 4.51.3, einops, numpy, requests. Pin cả model revision từ frozen input. `SWERANK_CRAWL_TOKEN` được quản lý bằng Actions secret; preflight đã từng xác nhận quota 5000/h, interval 4s với 4 shards. Không log giá trị token, không commit credential.

### D4. Vận hành batch

- Chạy pilot 20–50 repo, đo accepted per repo, selected yield, cache hit rate, thời gian API/checkout/graph/embedding/upload, disk usage, error categories.
- Chia 1.000 repo thành 20 shard (~50 repo/shard) hoặc batch nhỏ theo storage thực tế, max-parallel 4 khởi đầu; không tăng concurrency khi không đủ quota CPU/storage/API. Giới hạn tổng request theo quota chung.
- Ưu tiên đánh giá issue vừa thu thập trước khi tiếp tục scan PR; vẫn đảm bảo canonical policy nhất quán. Checkpoint theo PR và issue, cache theo exact input/model, reuse graph theo SHA, periodic artifact.
- Nếu timeout: `PARTIAL`, final artifact có checkpoint, kế tiếp restore đúng latest run và chỉ pending. Không chạy hai full workflows cùng phạm vi.
- Cập nhật global inventory và selected count sau mỗi batch. Điều kiện dừng là 1.000 unique selected đã kiểm tra, không phải 1.000 raw, 1.000 paths hoặc 1.000 repo.
- Nếu đạt mục tiêu giữa batch, cho in-flight issue kết thúc và upload; không hủy mất raw. Nếu hết 1.000 candidates mà chưa đủ, dùng reserve hoặc discover batch tiếp theo; không hạ tiêu chí.
- Tách raw/training/splits; chia train/validation/test theo repo ID, kiểm tra không giao benchmark và tránh code clones/temporal leakage. Chưa xem structural proxy là causal label đã xác minh.

## 7. Giai đoạn E — Hợp nhất code cuối cùng và merge main

### E1. Danh sách file code cần giữ/tích hợp

| File | Trạng thái |
|---|---|
| `src/collect/master_navigation_v2.py` | Có; thêm backlog-only và quota unique |
| `navigation_resume.py`, `navigation_preflight.py` | Có; giữ validation/restore |
| `navigation_progress.py`, `navigation_publish_progress.cjs` | Có; thêm selection/backlog counters |
| `run_navigation_chunk.py`, `navigation_smoke.py`, `watch_navigation_run.py` | Có; cập nhật status/mode |
| `typed_call_graph.py`, `navigation_graph.py` | Có; không đổi graph protocol âm thầm |
| `et1_single_root_paths.py`, `sample_sweloc.py`, `collect_all_pr_functions.py` | Có; dependencies |
| `master_navigation_report.py` | Có; bổ sung canonical/selected và backlog reports |
| `select_navigation_dataset.py` | Đã tích hợp, thêm validation/staging và kiểm thử |
| `build_benchmark_exclusions.py`, `discover_navigation_repos.py` | Có; nâng cấp discovery/alias check |
| `build_repository_inventory.py`, `crawl_navigation.py` | Đã có; inventory/backlog/discover/crawl/select/report |
| `.github/actions/restore-navigation/action.yml` | Có; cập nhật rolling latest recovery |
| `.github/workflows/master-navigation-v2.yml` | Có; thêm backlog/full expansion modes, selection, inventory |
| `tests/test_navigation_backlog.py`, `tests/test_repository_inventory.py`, discovery/pipeline/freeze tests | Đã có và pass local |
| `docs/CRAWL_NAVIGATION_GUIDE.md` | Đã tạo theo interface thực |
| `manifests/navigation-expansion-001/*`, `navigation-pilot-001/*`, `navigation-operations/*` | Đã sinh từ artifacts thật; names/URLs, metadata, inventory, validation và metrics |

Các đường dẫn viết tắt trong bảng thuộc `src/collect/` nếu không nêu khác. Không commit raw snapshots, ZIP, vector DB hay credential vào Git; lưu artifact/storage, commit manifests nhỏ, code, tests và docs. Gitignore output folders và work dirs.

### E2. Merge checklist

- [x] Kiểm tra branch ancestry, diff với main mới nhất; resolve conflicts, không overwrite main.
- [x] Review workflow triggers của các experiment cũ; mặc định manual hoặc branch-specific, không vô tình kích hoạt crawl full khi merge.
- [x] Commit theo nhóm: backlog+inventory; selection/report; discovery+quota; integration tests+docs.
- [x] CI pass, smoke thật, raw immutability, resume parity, benchmark exclusions, no credential exposure.
- [x] Hoàn thành backlog hoặc có danh sách blocker được ghi rõ và chấp nhận; không đánh dấu done giả.
- [x] Có report thực tế, danh sách repo đã crawl và ~1.000 candidates verified, link artifacts.
- [x] Mở PR vào main, review diff, merge với expected head SHA, verify main chứa commit cuối.
- [x] Gắn tag/version protocol, ghi commit/PR/workflow IDs, hướng dẫn rollback/re-run.
- [x] Sau merge chạy pilot từ main trước full expansion.

Ví dụ GitHub CLI (sau khi hoàn thiện tests và review):

```bash
git status
git diff --check
git add src/collect tests docs datasets/manifests .github
git commit -m "feat: finalize resumable navigation dataset pipeline"
git push -u origin integration/navigation-final
gh pr create --base main --head integration/navigation-final \
  --title "Finalize navigation dataset pipeline" --body "Backlog, selection, inventory, discovery, tests and docs"
gh pr checks
# Merge only after checks and review:
gh pr merge --merge
git fetch origin main
git log -1 origin/main
```

Không sử dụng `git push --force`. Nếu connector không hỗ trợ dispatch hoặc write bị chặn, báo rõ và dùng thao tác CLI/UI do người có quyền thực hiện, không tuyên bố chạy/merge thành công.

## 8. Definition of done và handover output

| Deliverable | Acceptance |
|---|---|
| Backlog | Identity list, 301 baseline reconcile, pending resolved hoặc error/retry record đầy đủ |
| Raw | Immutable, full graph/rank/path/snapshot, checksum và provenance |
| Selected | 1–4 hops, dedup unique, CSV links, all eligible paths, canonical, labels và integrity report |
| Inventory | Repo đã inspect/partial/complete/unstarted tách riêng, stable ID + URLs |
| Candidates | Khoảng 1.000 URL verified, benchmark exclusions, frozen checksum, reserve nếu cần |
| Crawl script | Backlog, discover, expansion, resume, aggregate có lệnh chạy thực tế |
| Tests | Unit + smoke + real artifact integration logs; no silent data loss |
| Documentation | `CRAWL_NAVIGATION_GUIDE.md` đúng interface triển khai |
| Main | PR merged, main SHA verified, no accidental duplicate crawl |
| Goal | >=1.000 selected unique issues đã validate; raw target ~10.000 là planning, không phải guarantee |

### Báo cáo sau mỗi run

```text
run_id / commit / input_digest / model_revision / graph_digest
repos_discovered / inspected / completed_scope / partial / with_issues
raw_unique / evaluated_unique / backlog_pending / invalid / errors
selected_unique / selected_paths / informative_training_issues
case_distribution / selected_hop_distribution / target_rank_distribution
cache_hits / new_embeddings / duration / artifact_bytes
benchmark_overlap / snapshot_validation_errors / duplicate_identities
goal_progress = selected_unique / 1000
status = COMPLETE | PARTIAL | FAILED (kèm scope)
next_checkpoint_run / artifact_links
```

## 9. Những giới hạn phải báo cáo trung thực

- Dataset single-root là proxy từ PR, chưa xác minh causal; issue text history chưa verified. Report baseline có 1.317 temporal-risk flags, 170 issue có parse errors, 79 query vượt 2048 tokens. Không tuyên bố benchmark sạch tuyệt đối chỉ vì repo exclusion list.
- Static graph có thể thiếu dynamic dispatch; raw paths là simple paths trong graph hiện có tối đa 8 hops, không phải tất cả runtime paths.
- Full raw text được giữ, embedding có cap 2048; không trộn ranking 8192.
- Không có đảm bảo 10 issue/repo hoặc 12,23% yield không đổi. Đo thực tế và mở rộng dựa trên thiếu hụt.
- 20 shard timeout trước đây không phải 20 shard hoàn tất; token hoạt động không đồng nghĩa hết bottleneck CPU/storage.
- Trạng thái triển khai và evidence mới xem mục 0. Backlog và discovery đã hoàn tất, pilot 20 repo đã review yield thấp; frozen model replay và CI pass. PR #4 đã merge, main SHA/tag verified; post-merge pilot parity pass cho toàn bộ 1.640 identities. Full expansion đến 1.000 selected chưa chạy.

**Thứ tự bắt buộc:** Restore → reconcile backlog → evaluate pending → selection + tests → inventory + discovery → pilot → merge main sau review → full expansion/resume đến mục tiêu 1.000 selected issues.
