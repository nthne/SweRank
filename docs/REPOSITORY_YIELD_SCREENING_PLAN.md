# SweRank — Repository Yield Screening & Expansion Plan

**Trạng thái:** Pilot 50 hoàn tất, 254 selected. Ngày 08/12/2026 người dùng yêu cầu chạy full expansion dù projection HOLD, hết pool thì discovery thêm để đạt 1.000 selected. Chính sách vận hành mới bên dưới thay thế điều kiện dừng theo yield trong lịch sử kế hoạch.
**Baseline:** 07/12/2026; main `37e676edb752a7d2b629504b93cefbb5b371ca49`.

## 0. Tiến độ triển khai — 07/12/2026

### Policy cách ly được chấp thuận — 09/12/2026

Người dùng yêu cầu giữ `max_functions=15000`, cách ly issue quá guard có audit, giữ raw và tiếp tục repo khác. Policy `oversized-corpus-audited-15000-v1` được ghi trong `manifests/navigation-full-expansion/policy.json`. Đây là kết quả terminal riêng, không phải evaluated hoặc selected. Công thức kiểm chứng: `raw = evaluated + quarantined + pending`; COMPLETE chỉ khi pending và errors bằng 0, mọi quarantine có bằng chứng hợp lệ.

Receipt `quarantine.json` gắn stable identity, nguyên raw row/query/target/base SHA, số production functions thực tế >15.000, hash graph, graph implementation và checksum/size snapshot; giữ cả error cũ nếu có. Chỉ error string không đủ để cách ly. Receipt sai, graph/snapshot/raw thay đổi hoặc corpus không vượt ngưỡng vẫn fail closed. Không tạo `result.json`, ranking hay path giả. Các issue hợp lệ còn lại dùng nguyên protocol hiện hành.

Collector tái sử dụng receipt qua resume và không đánh giá lại mẫu đã cách ly hợp lệ. Inventory, heartbeat và aggregate xuất riêng `quarantined_unique`/`quarantined_issues.jsonl`, vẫn giữ row trong raw cùng con trỏ artifact. `validate_report` kiểm binding audit và số liệu; không cho tính quarantine vào evaluated/selected. Phục hồi batch hiện tại bằng scoped resume shard 1 từ `48201657827`, giữ nguyên 19 index còn lại, rồi nối controller để xử lý tiếp đến goal và discovery thêm khi cần.

### Aggregate dừng vì corpus vượt giới hạn — 09/12/2026

[Run 48201657827](https://github.com/nthne/SweRank/actions/runs/48201657827) đã hoàn tất workers nhưng aggregate FAILED: 2.765 raw, 2.764 evaluated, 1 pending, 343 selected tạm; không có benchmark overlap hoặc duplicate identities. Mẫu còn lại là `adapter-hub/adapters#427`, PR 437, base `56be559005089198ac9558cedd0c60ae4e055c9d`, shard 1. `evaluate_issue` dừng ở guard `corpus_too_large` trước embedding vì production corpus vượt `max_functions=15000`; không có `result.json` hợp lệ. Raw và toàn bộ checkpoint vẫn được giữ. Chạy lại cùng protocol không giải quyết giới hạn này.

Aggregate phát hiện `processing_failures` nhưng trước đây chỉ báo `inventory integrity errors`; publisher vẫn trả success khi inventory integrity bằng 0, khiến cả 20 worker xanh. Bản sửa diagnostic làm worker fail ngay sau khi xuất checkpoint/index, ghi lỗi gốc kèm repo/issue/base SHA trong report và in số functions thực tế cùng giới hạn khi guard xảy ra. Guard, model/graph/selection và điều kiện COMPLETE giữ nguyên. Evidence: `manifests/navigation-full-expansion/aggregate-failure-48201657827.json`.

Controller `48219271303` đã dừng theo hard gate. Mẫu quá giới hạn chưa bị bỏ hoặc đánh dấu evaluated/selected. Policy cách ly đã được người dùng chấp thuận ở mục trên; số 343 selected tại run lỗi chưa phải nghiệm thu COMPLETE. Chỉ chốt sau scoped recovery và đối chiếu audit/report mới.

### Chỉ đạo full expansion — 08/12/2026

Policy `exhaust_pool_until_goal` được ghi tại `manifests/navigation-full-expansion/policy.json`. Giữ nguyên kết quả pilot HOLD; chỉ bỏ điều kiện dừng vì conservative projection/minimum raw yield. AST, full query/source, model/graph revision, benchmark exclusions, stable issue identity, bảo toàn baseline và pending/integrity/overlap bằng 0 vẫn bắt buộc. Chế độ mặc định `pilot_pass` vẫn đòi PASS.

Controller remote `navigation-full-expansion.yml` bắt đầu từ report `48018547869` (2.140 evaluated, 254 selected) và screening checkpoint `47875997550`. Xử lý pool còn lại theo ranking, gồm A/B/C/D/Unknown và budget-PARTIAL có cache hợp lệ; quota 10/repo, batch tối đa 100, batch cuối có thể 1–99 repo. PARTIAL phải collect tiếp bằng cùng validator; không gắn completion giả. Repo zero-yield vẫn được ghi inventory và không chạy lại.

Mỗi batch freeze baseline/report/ranking/handoff checksums; gate được tái lập từ ranking pilot gốc, không lấy ranking của pool mới để diễn giải lại pilot. Báo cáo batch phải COMPLETE, giữ nguyên mọi baseline row/result/selection, không phát sinh identity ngoài batch. Low-yield vẫn được ghi HOLD trong metrics nhưng controller tiếp tục sau khi hard checks đạt. Đủ 1.000 selected thì hoàn tất batch hiện tại và giữ cả phần vượt goal.

Khi hết pool mà selected còn thiếu: discovery mới 1.000 primary + 400 reserve, loại stable IDs/tên/aliases của mọi assignment trước đó (kể cả repo zero-yield hoặc bị reject), refresh benchmark union, freeze session mới rồi chạy screening nhẹ và full expansion. `assigned_repositories.json` đi theo mọi master-input, không chỉ các repo có raw issues. Controller chạy trong Actions, lưu checkpoint/evidence và tự chuyển sang run kế tiếp trước giới hạn job; không phụ thuộc tiến trình cục bộ. Lỗi chất lượng hoặc workflow failure giữ checkpoint để kiểm tra trước khi resume.

Kiểm chứng implementation: 16 tests expansion (gồm override, hard-gate rejection, tail batch, không dispatch trùng khi chờ và discovery khi hết pool), 4 tests discovery, compileall và actionlint pass. Run thực tế được đối chiếu sau dispatch; phần dưới ghi kết quả pilot và lịch sử trước chỉ đạo mới.

### Kết quả nghiệm thu mới nhất — 08/12/2026

[Pilot cuối 48018547869](https://github.com/nthne/SweRank/actions/runs/48018547869) SUCCESS 23/23 jobs, report COMPLETE sau khi resume run đầu `47954373208`. Frozen input từ [preparation 47953432212](https://github.com/nthne/SweRank/actions/runs/47953432212): đúng 50 stable IDs mới, toàn bộ tier A, quota 10; 500 raw đã confirmed trong screening, không phải dự báo được kiểm độc lập.

| Metric | Pilot mới | Tổng với baseline |
|---|---:|---:|
| Repositories trong pilot | 50/50 | — |
| Raw / evaluated unique | 500 / 500 | 2.140 / 2.140 |
| Raw/repo | 10 | — |
| Selected unique issues | 52 (10,4% raw) | 254 |
| Informative training issues | 41 | 206 |
| Selected paths | 93 | 443 |
| Pending / integrity errors / benchmark overlap / duplicate identities | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 |

Giữ đủ mẫu số 50: không repo zero-raw, có 20 repo zero-selected. Tái sử dụng đủ 500 accepted rows từ screening cache; pilot không gọi lại API collection. Đối chiếu lại toàn bộ baseline row/result/selection: không thay đổi. Model revision, token budget, graph hash/depth và selection protocol giữ nguyên. Gate được tái lập offline; chênh float của projection là `1,78e-15` trong tolerance `1e-12`, không đổi quyết định.

**Scale gate HOLD**, chỉ còn lý do `conservative_selected_projection_insufficient; stratified_pilot_or_more_evidence_required`. Raw productivity và integrity đạt; conservative selected yield q10 của tier A là 8,4% (median 10,4%, q90 12,2%; bootstrap 5.000 lần theo 50 repositories). Pool còn lại có 823 raw lower bound nhưng chỉ tier A đã được calibrate; conservative selected projection = 14,28, trong khi còn thiếu 746 selected để đạt goal. B/C/D/Unknown chưa có pilot calibration, lower bound selected yield bằng 0. Full expansion chưa được dispatch.

Evidence: `manifests/navigation-pilot-screened-001/validation.json` và `pilot_50.json`; raw/snapshots/vector cache giữ trong các artifact, không đưa vào Git. Bước tiếp theo cần thêm evidence theo tier và/hoặc mở rộng nguồn repositories trước khi xét lại gate; giữ các threshold và ground truth hiện tại.

### Lịch sử triển khai và kiểm chứng

Đã có input/identity validation, successful-response cache theo frozen session, bounded metadata/PR screening, shared AST collector, audit recovery, beta-binomial capped yield và deterministic cost-normalized ranking. CLI `screen`, `rank-screened`, `prepare-screened`, `evaluate-screened` đã tích hợp. 138 tests local và actionlint pass; bundle thật xác nhận 1.400 IDs, 20 repo pilot cũ nằm trong latest baseline. Graph/model protocol không đổi.

Workflow `navigation-screening.yml` hỗ trợ metadata/prs/rank/pilot_prepare; bootstrap trước khi workflow có trên main chỉ qua request JSON riêng trên feature branch, không chạy full crawl khi push thông thường. Vòng nhẹ dùng 20 shards, max-parallel 4, interval 4s, tối đa 100 closed PR/repo. Adapter/readiness đã có implementation và tests; handoff/pilot thật 50 repo chưa chạy. Full expansion chờ scale gate PASS.

Vòng nhẹ thật: run `47682048772` giữ cache đủ 20 shards; một repo tắt pull requests trả PR endpoint 404. Sau kiểm tra metadata `has_pull_requests=false`, [scoped recovery 47775209944](https://github.com/nthne/SweRank/actions/runs/47775209944) SUCCESS: 1.400 statuses gồm 609 EXHAUSTED_ZERO, 770 INSUFFICIENT_EVIDENCE, 20 ALREADY_PROCESSED và 1 REJECTED/pull_requests_disabled. Có 689 repo có linked PR, 341 repo có ít nhất 5; tổng 5.937 linked PR quan sát trong bounded sample. Chưa AST nên confirmed raw = 0, không suy ra toàn bộ repo zero-yield từ mẫu chưa đủ.

Nhóm lấy bằng chứng AST đầu tiên được freeze tại `manifests/navigation-screening-operations/ast-frontier-100.txt` và policy JSON. Score acquisition dùng `min(linked,30)/(1+sqrt(size_kb/median_pool_size_kb))`, median 12.717 KB trên 341 repo có >=5 linked PR. Không dùng navigation/target rank. Mỗi repo tối đa 30 linked PR vòng đầu, mỗi shard tối đa 200 HTTP attempts; graph và embedding chưa chạy. `source_run` chỉ có scoped cache được bổ sung bằng `cache_run` full checkpoint; đối chiếu monotonic bảo toàn accepted rows và immutable cache.

[AST run 47776855829](https://github.com/nthne/SweRank/actions/runs/47776855829) đang xử lý frontier 100 repo; bốn shard đầu đã upload checkpoint khi chạm budget 200 requests, trạng thái PARTIAL được báo trung thực. Shard 0 xác nhận 7 raw ở `sktime/pytorch-forecasting` sau 30 linked PR và 2 raw ở `ggozad/oterm` trước budget. Đây là số liệu cục bộ, chưa phải kết quả toàn pool hoặc pilot. CI head `77205fc` SUCCESS với 130 tests.

Adapter freeze đúng 50 repo mới đủ tier A/B/C, pin ranking/baseline/protocol và physical artifact ID/digest. Trước khi cài cache, adapter kiểm checksum, shared patch/single_root validator, source SHA, full query/closed issue, stable identity, benchmark và canonical audit. Giữ mọi accepted variant; repo 7–9 raw giữ progress và tiếp tục collection, chỉ quota 10 mới có completion theo quota (không tuyên bố hết history). Resume giữ frozen API/page/source cache, handoff provenance và bộ đếm chi phí. Tests kiểm cache reuse không phát sinh HTTP, tampered source, quota, baseline parity và HOLD/PASS.

Readiness giữ đủ mẫu số 50, so sánh nguyên baseline row/result/selection, đo confirmed/incremental raw, API/cache/CPU/artifact bytes và bootstrap 5.000 lần theo repository (seed 20261207). Projection dùng conservative raw của pool còn lại và q10 selected yield theo tier; tier có dưới 10 repo pilot nhận lower bound 0, cần stratified pilot trước ngoại suy. Thiếu bằng chứng, raw <350, pending/integrity hoặc projected selected không đủ shortfall đều HOLD. Chưa có quyết định readiness từ dữ liệu pilot thật.

[PR #6](https://github.com/nthne/SweRank/pull/6) đã merge tại `6bf10120568f1363bf5922cde4432869d385a198`; CI push `47779775254` và PR `47779784639` đều SUCCESS, 138 tests. [PR #7](https://github.com/nthne/SweRank/pull/7) sửa accepted view sau budget interruption đã merge tại `7ad3b083ee5d248d6cf7715c0f5233530b7fffe9`, CI `47781133623` SUCCESS với 139 tests. Smoke đầu `47780116707` bị guard chặn do chọn nhầm checkpoint cap 10 cho legacy smoke cap 100; không evaluation hoặc thay đổi baseline. [Replay đúng nguồn cap 100 — 47781575693](https://github.com/nthne/SweRank/actions/runs/47781575693) SUCCESS 4/4 jobs: isolated replay giữ nguyên graph/path/case/target rank, max score difference `8.940696716308594e-08`. Input/checkpoint `47542767490` cùng nguồn replay đã pass trước đây; đây là replay một frozen issue, không phải pilot 50 hoặc đánh giá lại toàn baseline. Offline handoff validator đã kiểm 7 canonical raw thật của `sktime/pytorch-forecasting` từ artifact `screening-cache-0`, không phát sinh HTTP, source cache giữ nguyên. Repo PARTIAL chưa đủ điều kiện handoff. Baseline vẫn 1.640 evaluated / 202 selected; screening raw chưa được tính thành evaluated/selected.

Evidence sớm từ 8 shard AST đã kết thúc: 34 repo có log kết quả, 75 raw confirmed (gồm accepted progress của repo PARTIAL), 6 repo có >=7 confirmed nhưng một repo trong số đó còn PARTIAL. Chưa có repo FAILED trong 8 shard này. Đây không phải tổng kết toàn frontier hoặc bằng chứng đủ top 50.

Đã freeze frontier tiếp theo `ast-frontier-341.txt` và policy tương ứng: đủ 341 repo có >=5 observed linked PR, cùng ordering linkage/cost từ report `47775209944` trước AST, 100 IDs đầu trùng frontier ban đầu. Chỉ mở rộng khi frontier 100 COMPLETE và chưa đủ 50 repo eligible. Giữ linked budget 30, một frozen PR page, 900 HTTP attempts/shard, max-parallel 4, interval 4s. Continuation local giữ tối đa hai budget resumes mỗi frontier; gặp lỗi ngoài budget, cache thiếu shard hoặc thay đổi main ngoài head đã review thì dừng để kiểm tra. Pilot chỉ tự chuẩn bị khi có 50 repo eligible và smoke pass; full expansion vẫn chờ readiness thực nghiệm.

Evidence tổng hợp đã commit tại `manifests/navigation-screening-operations/validation.json`. Trạng thái tổng thể vẫn SCREENING_IN_PROGRESS; chưa freeze/chạy pilot 50, chưa có scale gate thực nghiệm và chưa chạy full expansion. [PR #8](https://github.com/nthne/SweRank/pull/8) đã merge frontier 341; source/workflow/tests không đổi so với CI 139 tests.

Lượt AST đầu `47776855829` đã kết thúc với đủ 20 cache checkpoints: 178 raw confirmed, 13 repo eligible, 18 PARTIAL do budget và không có FAILED. [Resume 47824294987](https://github.com/nthne/SweRank/actions/runs/47824294987) đang chạy với budget 900 requests/shard. Chưa đủ 50 repo để freeze pilot; nếu frontier 100 chưa đủ thì mở rộng 341, rồi chỉ deepen có kiểm soát tới 200 linked PR / 20 pages nếu vẫn thiếu. Repo đã quota 10 tái sử dụng checkpoint, không mở thêm history.

Người dùng đã yêu cầu chạy pilot 50, kiểm kết quả rồi tự chạy full expansion nếu đạt. Đường full expansion bổ sung workflow `navigation-expansion-prepare.yml`: kiểm lại PASS từ chính frozen manifest/report/ranking/reuse receipts, pin checksum và đối chiếu baseline mới nhất chứa nguyên mọi validated row trước đó. Chỉ sau đó mới freeze batch 50–100 repo chưa xử lý và chuyển cache qua cùng adapter. Mỗi batch phải giữ protocol, không overlap, pending/integrity/benchmark errors bằng 0; projection selected của pool còn lại được kiểm lại theo tiến độ thật. HOLD không mở batch tiếp. Nếu đã đủ 1.000 selected nhưng run còn pending thì hoàn tất batch đang chạy trước khi dừng; giữ cả phần vượt goal. Đây là implementation/validation cho conditional execution, không phải kết quả pilot hoặc full expansion đã chạy.

Khi pilot mở rộng PR history từ cache, collector dùng cùng `observe_prs` của screening để phát hiện duplicate page drift và snapshot mâu thuẫn SHA/closing issue trước khi collect. Canonical row/audit vẫn giữ nguyên; conflict dừng để kiểm tra, không chuyển thành negative sample.

## 0.1. Sửa run budget checkpoint — 08/12/2026

Frontier 100 `47824294987` SUCCESS 23/23 jobs: 358 raw, 21 eligible. Frontier 341 `47840460296` SUCCESS 23/23 jobs: 732 raw, 27 eligible. Deepen run `47875997550` đã lưu đủ 20 shard caches và report: 1.323 raw, 93 eligible (67 A, 26 B), không có FAILED repo; 19 repo budget-PARTIAL làm các guard job và guard tổng hợp báo failure. Top 50 đều tier A, quota 10 confirmed: 500 raw. Kiểm offline checkpoint shard 0 xác nhận đủ 76 canonical raw / 18 repo và cache source/API/page giữ nguyên sau khi chạm 900/900 requests.

Sửa điều kiện mở pilot: ranking vẫn ghi PARTIAL cho toàn pool, giữ nguyên 19 checkpoint chưa xong; có thể freeze đúng 50 repo eligible đã hoàn tất screening, đồng nhất input/identity/benchmark và vượt shared cache/AST/audit validator. Repo PARTIAL không được đưa vào pilot. FAILED hoặc PARTIAL vì nguyên nhân ngoài budget vẫn chặn preparation. Manifest pilot ghi rõ source status và số repo deferred, không tuyên bố toàn pool COMPLETE. Full expansion vẫn phải tái lập gate PASS từ pilot thật.

Preparation dùng một bản cache khi source đã là frozen checkpoint, tránh tải/nhân bản lại cùng source nhiều lần. Các batch screened 50–100 repo cho phép mỗi chunk evaluate đủ quota của số repo được gán vào shard (30 issues cho pilot 50), vẫn cap 10/repo và giữ time limit 4.500 giây/chunk. Graph/model/selection protocol không đổi. Kết quả pilot thật và scale gate sẽ ghi sau khi chạy.

## 1. Mục tiêu và baseline

| Metric | Giá trị |
|---|---:|
| Evaluated raw issues | 1.640 |
| Selected issues | 202 |
| Informative training issues | 165 |
| Selected paths | 350 |
| Pending | 0 |
| Selected yield | 12,32% |
| Selected còn thiếu | 798 |
| Primary / reserve candidates | 1.000 / 400 |
| Pilot cũ | 20 repo, 12 raw, 1 selected |
| Raw/repo pilot cũ | 0,6 |

Nguồn baseline đã được kiểm tra ở lượt audit trước: [validation](https://github.com/nthne/SweRank/blob/main/manifests/navigation-operations/validation.json), [pilot](https://github.com/nthne/SweRank/blob/main/manifests/navigation-pilot-001/validation.json), [guide](https://github.com/nthne/SweRank/blob/main/docs/CRAWL_NAVIGATION_GUIDE.md). Baseline run `47664803843`, discovery `47645773005`, backlog `47635033260`.

Mục tiêu: screening toàn bộ 1.400 repository, xếp hạng expected yield, pilot 50 repository đứng đầu, thu trung bình 7–10 raw issues/repo (350–500 raw issues), sau đó mở rộng theo batch đến 1.000 selected unique issues. Pilot cũ có 15/20 repo không thu được issue hợp lệ; stars và open issues không đủ để dự đoán lịch sử bug fixes.

## 2. Protocol bất biến

- Không LLM filtering, không BM25. Tái sử dụng `single_root`, `fixing_issues`, `is_source`, patch validation hiện có.
- Một sample = `(repo_id, issue_number)`, canonical PR merge sớm nhất trong phạm vi đã quan sát. Không đổi sang PR muộn hơn để dễ evaluate.
- Ground truth là single existing modified production function proxy, chưa xác minh causal ground truth.
- SweRankEmbed-Small revision `745d2a06103a66d3cfa600aa52fc0d3523010daa`, token budget 2048, lưu full query/source gốc. Graph protocol `typed-v2-full-source-v1`, raw depth 8, max functions 15000.
- Selection production path 1–4 hops, entry Top 10; Case 1 entry rank tốt hơn target, Case 2 target ngoài Top 10. Canonical ưu tiên entry rank, hop count, node sequence, path ID.
- Giữ raw dataset, tất cả raw paths, non-informative selected issues. Quota 10 chỉ áp dụng collection mới, không cắt giảm hồi tố hoặc trộn checkpoint cap 100 với cap 10.
- Benchmark exclusion theo tên, stable ID, alias; đủ sáu benchmark hiện có, union manifest lịch sử. Không khẳng định loại trừ mọi benchmark ngoài phạm vi.
- Token chỉ dùng qua cơ chế secret hiện có, không ghi log/file/Git.

## 3. Flow

```mermaid
flowchart TD
 A[1400 frozen candidates] --> B[Identity and benchmark checks]
 B --> C[Metadata and bounded PR screening]
 C --> D[Exact AST validation and cache]
 D --> E[Expected yield and uncertainty]
 E --> F[Rank repositories]
 F --> G[Top 50 pilot]
 G --> H[Graph and embedding evaluation]
 H --> I[Raw selected indexes and report]
 I --> J{Quality and yield gate}
 J -->|Hold| K[Refine screening or reserve]
 K --> C
 J -->|Pass| L[Ranked batches 50-100 repos]
 L --> M[Aggregate with baseline]
 M --> N{1000 selected unique issues}
 N -->|Not yet| L
 N -->|Reached| O[Freeze and audit dataset]
```

## 4. Code organization

```text
src/collect/
  screen_navigation_repositories.py  # orchestrator, checkpoint
  screen_repository_metadata.py      # identity and metadata
  screen_repository_prs.py            # PR screening, AST validation
  estimate_repository_yield.py       # prediction + uncertainty
  rank_repository_candidates.py      # deterministic ranking
  prepare_screened_pilot.py          # freeze pilot manifest
  evaluate_screened_pilot.py         # metrics and readiness
  crawl_navigation.py               # CLI integration
  master_navigation_v2.py           # reuse cache and accepted rows
  navigation_resume.py              # reuse validation and merge
  navigation_exclusions.py          # reuse exclusions
  publish_navigation_shard.py        # existing artifact layout
  aggregate_navigation_indexes.py   # existing global dedup
  select_navigation_dataset.py       # existing selection
tests/
  test_repository_screening.py
  test_expected_yield.py
  test_screened_pilot.py
.github/workflows/navigation-screening.yml
docs/REPOSITORY_YIELD_SCREENING_PLAN.md
```

Các tên module là đề xuất; tái sử dụng collector, không tạo implementation trùng. Checkout main, đọc guide, xác nhận schema và tạo branch `feature/navigation-yield-screening`. Không tự chạy full crawl khi push.

## 5. Input và identity

Đọc `manifests/navigation-expansion-001/`:

- `candidate_repositories_1000.txt`, `candidate_repositories_1000_urls.txt`
- `reserve_repositories.txt`, `candidate_metadata.json`
- `repository_inventory.csv`, `exclusions.json`, `discovery_metadata.json`

Kiểm checksum, mapping ID/name/URL, 1.400 unique IDs. Refresh benchmark identities và inventory từ baseline mới nhất. 20 repo pilot cũ thuộc pool: giữ kết quả nhưng không tính là repo mới; chỉ resume có provenance. Repo đổi tên dùng stable ID. Repo private/archived/deleted/disabled phải có rejection record.

Metadata: repo_id, canonical name, URL, language, stars, size_kb, created_at, pushed_at, has_issues, closed issue count (nếu đo được), merged PR count (nếu đo được), observed linked PRs, provenance, status. Không dùng open issues thay cho closed issues. Count chưa đo được để null. GitHub search count phải lưu query, scope, timestamp, incomplete flag.

## 6. Progressive screening

### A. Lightweight PR screening toàn pool

Lấy tối đa 100 closed PR records/repo ban đầu theo ordering hiện tại (`updated desc`), freeze pages. Giữ merged PR có closing keyword liên kết issue cùng repo. Thống kê observed/merged/linked PRs, end-of-history và budget. Không clone, graph, embedding.

Phân biệt `EXHAUSTED_ZERO`, `LOW_YIELD`, `INSUFFICIENT_EVIDENCE`, `PARTIAL`, `FAILED`. Không có linked PR trong mẫu đầu không chứng minh toàn repo không có issue.

### B. Exact AST validation

Tối đa 30 linked merged PR/repo vòng đầu; ưu tiên repo nhiều ứng viên.

1. Lấy PR detail, danh sách files đầy đủ, patch; validate completeness.
2. Dùng production/test/documentation rules hiện có; không loại PR chỉ vì có thêm test/doc edits.
3. Lấy source base/head SHA; chạy `single_root` xác minh mọi production edits nằm trong một existing function.
4. Xác minh closed issue và query không rỗng; lưu full title/body, metadata.
5. Dedup stable identity, canonical PR và audit alternatives.
6. Dừng khi đủ 10 accepted unique issues hoặc hết bounded scope/budget.

Lưu rejection reason: incomplete patch, missing source, new/deleted function, outside-function edit, multiple functions, non-closed issue, duplicate, benchmark overlap, API deferred. Transient errors không tính negative sample.

### C. Mở rộng có kiểm soát

Tăng budget repo tiềm năng tới giới hạn collector (200 linked PR, 20 PR pages), dừng sớm khi quota đủ. Ưu tiên repo đã xác nhận 7–9 raw. Nếu không đủ 50 repo tốt, báo thiếu và tiếp tục screening/reserve, không hạ tiêu chí ground truth.

Vòng A tối đa khoảng 1.400 page requests chưa tính identity refresh. Vòng B nếu áp dụng toàn pool có thể tới 42.000 PR candidates trước detail/files/source/issue requests. Do đó dùng budget configurable, checkpoint theo batch, mở rộng có chọn lọc. Interval 4s, max-parallel 4 ban đầu; kiểm quota/secondary limits, không tăng concurrency vô điều kiện.

## 7. Cache và handoff

```text
screening_cache/owner__repo/
  repository.json
  pr_pages/<hash>.json
  source_cache/<hash>.json
  pr_audit.jsonl
  collection_progress.json
  accepted_issues.jsonl
  screening_result.json
```

Dùng schema row/audit/checkpoint hiện có. accepted_issues là view, không phải nguồn identity thứ hai. Atomic write, phục hồi audit cuối bị cắt. Lưu candidate digest, scope, API counters, processed PR IDs, source SHA, timestamps. Cache mutable pages theo frozen screening session, source theo immutable commit. Không cache lỗi API như success.

Adapter chuyển accepted rows sang resume/backlog evaluation, giữ source cache/processed PR IDs, validate identity/benchmark/protocol. Repo partial không được tạo collection complete giả. Đọc frozen pages trước khi mở rộng scope, audit thay đổi, không trộn pages khác snapshot tùy tiện. Giữ cache repo không được chọn pilot. Chỉ tính evaluated/selected sau validation.

## 8. Expected yield và uncertainty

Quota Q=10. Với từng repository:

- n: số linked merged PR đã kiểm tra hoàn chỉnh, không tính transient errors.
- k: số PR tạo ít nhất một accepted unique issue.
- a: số accepted unique raw issues đã xác nhận, cap 10.
- M: số linked merged PR còn có thể kiểm tra trong bounded scope; nếu ước tính, lưu M_low/M_mid/M_high.

Beta(1,1) smoothing: `p=(k+1)/(n+2)`. Không dùng a/n làm xác suất nếu một PR có nhiều issue. Giả định bảo thủ mỗi PR thành công tạo một unique issue mới; điều chỉnh theo novelty rate nếu trùng issue.

Dự báo điểm: `expected_raw=min(10,a+M*p)` (xấp xỉ, không phải kỳ vọng chính xác của biến bị cap). Nếu exhausted: expected_raw=a. Nếu a=10: quota confirmed. Nếu M unknown hoặc n quá ít: chỉ công bố confirmed lower bound a, flag insufficient evidence.

Phiên bản tốt hơn: Beta-binomial posterior predictive cho X success trong M PR còn lại, tính E[min(10,a+X)] và quantile 10%, 90%. Sensitivity theo M_low/M_mid/M_high. PR history không IID, duplicate issue ảnh hưởng yield; calibrate trên pilot.

| Repo | n | k=a (ví dụ) | M | Expected raw |
|---|---:|---:|---:|---:|
| A | 20 | 8 | 30 | 10 |
| B | 20 | 2 | 20 | 4,73 |
| C | 20 | 0 | 10 | 0,45 |
| D | 20 | 10 | 0 | 10 confirmed |

Dự báo selected ban đầu: `expected_selected=expected_raw*(202/1640)`. Sau pilot cập nhật theo tier và uncertainty. Không dùng target rank/navigation outcome chưa đánh giá làm screening feature.

## 9. Ranking và output

| Tier | Điều kiện |
|---|---|
| A | 10 raw confirmed |
| B | 7–9 raw confirmed |
| C | a<7 nhưng conservative projection cao, evidence đủ |
| D | Low yield có evidence |
| Unknown | Insufficient evidence hoặc partial |

Trong tier: `score=conservative_yield/(1+normalized_remaining_cost)`. Cost gồm API calls, clone size, graph/embedding cost proxy; normalize theo median/quantile pool, lưu trọng số/version. Không cộng KB với request count trực tiếp. Stable tie-break: confirmed count giảm dần, score giảm dần, repo ID tăng dần. Projection thấp hơn a là lỗi.

```text
manifests/navigation-screening-001/
  input_provenance.json
  screening_config.json
  repository_metadata.csv
  screening_results.jsonl
  repository_ranking.csv
  eligible_repositories.txt
  insufficient_evidence.csv
  rejected_repositories.csv
  screening_summary.json
  pilot_50.txt
  pilot_50.json
  checksums.json
```

Ranking fields: repo_id, repo, status, tier, observed_prs, linked_prs_checked, successful_prs, accepted_unique, M_low/M_mid/M_high, expected_raw, conservative_raw, expected_selected, estimated_cost, score, quota_reached, stop_reason, cache_path, provenance. Pilot manifest pin 50 IDs, names, input digest, ranking version, cache artifact IDs, baseline run.

## 10. Pilot top 50

Chọn 50 repo mới score cao nhất, kiểm identity/exclusion. Reuse screening cache, evaluate mọi canonical accepted row, tối đa 10/repo. Nếu còn quota/history, tiếp tục collection theo protocol. Không loại zero-yield repo khỏi denominator.

Nếu screening đã xác nhận 10 raw, pilot chủ yếu kiểm cache handoff và evaluation, không phải validation độc lập của dự báo. Freeze predicted yield trước mở rộng history, báo confirmed và incremental yield riêng. Top 50 có selection bias; trước ngoại suy toàn pool, chạy thêm nhóm stratified (ví dụ 10 repo mỗi tier B/C/D nếu có).

Giữ model, graph, selection. Publish raw, selected, compact indexes theo shard.

| Metric | Ý nghĩa |
|---|---|
| Accepted raw/repo | Năng suất thu thập |
| Evaluated/repo | Năng suất đánh giá |
| Selected/repo | Đóng góp vào mục tiêu |
| Informative/repo | Supervision |
| Selected/raw | Selection yield |
| Zero-yield rate | Chất lượng screening |
| Quota attainment | Tỷ lệ đạt 10 |
| Accepted from cache/new | Handoff efficiency |
| API calls/accepted | API cost |
| CPU time/evaluated | Graph/embedding cost |
| Cache hit rate | Reuse |
| Prediction error | Calibration |
| Pending, integrity errors | Chất lượng |
| Benchmark overlap, duplicates | Leakage/uniqueness |

Báo per-repo metrics, rejection reasons, thời gian, artifact size, stop reason; global cases/hops, informative decision states và positive-negative pairs.

## 11. Scale readiness gate

| Gate | Điều kiện đề xuất |
|---|---|
| Scope | 50/50 repo có trạng thái rõ |
| Raw productivity | 350–500 raw unique, mean >=7 |
| Evaluation | pending=0, canonical rows validated |
| Integrity | 0 lỗi, 0 benchmark overlap, 0 duplicate identities |
| Protocol | revision/token/graph hash đúng |
| Reuse | Không crawl lại checkpoint hợp lệ |
| Selected productivity | Conservative projection đủ đạt goal từ pool còn lại |
| Operational | Không mất checkpoint, đủ storage/retry budget |

Raw mean >=7 nhưng selected yield thấp vẫn HOLD. Dùng selected/repo, dự báo theo tier và repo còn lại; bootstrap theo repository hoặc sensitivity thấp/trung bình/cao, không coi issue độc lập. Nếu uncertainty cao, thêm stratified pilot. Publish `scale_readiness.json` với PASS/HOLD, reasons và review decision.

Baseline còn thiếu 798 selected. Ở yield 12,32% cần khoảng 6.478 evaluated raw mới.

| Raw/repo | Selected yield | Repo cần thêm (ước tính) |
|---:|---:|---:|
| 10 | 12,32% | 648 |
| 8 | 12,32% | 810 |
| 7 | 12,32% | 926 |
| 5 | 12,32% | 1.296 |
| 7 | 8,33% | 1.369 |

Sau pilot trừ selected mới khỏi shortfall. Không bảo đảm kết quả từ kỳ vọng.

## 12. Full expansion

Batch 50–100 repo, ưu tiên A/B; freeze manifest và ordering. Restore cache → collect quota nếu có thể → evaluate pending → validate raw → selected → compact index → aggregate baseline → check goal.

20 shards, max-parallel 4 khởi đầu; điều chỉnh theo API/CPU/storage đo thực tế. Bounded chunks, upload checkpoint trước khi kết thúc. PARTIAL khác COMPLETE; lỗi thật có retry record. Không chạy trùng scope, không xóa artifact cũ.

Dừng ở ranh giới batch/run khi >=1.000 validated selected unique issues; không xóa phần vượt. Nếu thiếu, dùng reserve rồi discovery mới theo exclusion/inventory. Informative count báo riêng, không đổi goal thành 1.000 informative.

## 13. CLI và workflow contract

Các lệnh dùng frozen input/checkpoint; `--ranking` và `--output` ở đây là thư mục:

```bash
python src/collect/crawl_navigation.py screen --input screening-input/candidates --baseline-report screening-input/baseline --baseline-run 47664803843 --exclusions screening-input/exclusions.json --quota 10 --stage exact --linked-budget 30 --output dataset/screening-001
python src/collect/crawl_navigation.py rank-screened --screening dataset/screening-001 --output dataset/screening-001/ranking
python src/collect/prepare_screened_pilot.py --ranking dataset/screening-001/ranking --screening dataset/screening-001 --frozen screening-input --cache-provenance screening-cache/download_provenance.json --output dataset/pilot-screened-001
python src/collect/evaluate_screened_pilot.py --manifest dataset/pilot-screened-001/master-input/pilot_manifest.json --baseline screening-input/baseline --report dataset/reports-pilot --ranking dataset/screening-001/ranking --reuse indexes/*/pilot_reuse.json --output dataset/pilot-readiness
```

`navigation-screening.yml`: manual dispatch, mode metadata/prs/rank/pilot_prepare, frozen input, screening_run, max requests, shard scope, budget, resume source. CI và identity validation trước screening. Publish compact report + cache artifact, không upload secret.

Adapter tạo `master-input` và `navigation-baseline` tương thích `master-navigation-v2.yml` và chuyển cache hợp lệ. Sau adapter validation, dùng workflow expansion hiện có: `mode=expansion`, `input_run=<frozen pilot/batch run>`, `primary_run=0` cho fresh, `primary_run=<latest compatible run>` cho resume. Không truyền screening artifact chưa chuyển đổi như raw checkpoint.

`navigation-expansion-prepare.yml` nhận `source_run=<complete screening>`, `baseline_run=<latest complete evaluation>`, `gate_run=<pilot PASS>`, `batch_number`, `count=50..100`. Workflow độc lập này kiểm/recompute gate trước khi xuất handoff, không chạy model. Sau khi preparation thành công mới dispatch master với fresh `primary_run=0`; các lần resume giữ cùng input/batch và checkpoint mới nhất. Gate report gắn checksum manifest, ranking, canonical issues và inventory; không chấp nhận đổi nhãn HOLD thành PASS.

## 14. Kiểm thử

- Identity: rename alias, benchmark ID, duplicate, stale inventory, pilot cũ không tính mới.
- Screening: pagination, end-of-history vs budget, incomplete response, 403/429/deferred, patch rejection, allowed test/doc edits, multi-issue PR, canonical PR.
- Cache: interrupted audit, atomic writes, resume không gọi lại request hợp lệ, schema mismatch, SHA validation.
- Yield: n=0, M unknown, k<=n, a<=10, lower bound, exhausted, duplicate-adjusted forecast, tie-break.
- Pilot: frozen 50 IDs, cap 10, denominator không cherry-pick, baseline unchanged, cache handoff.
- Evaluation: model/graph parity, raw 0–8, selected 1–4, canonical, teacher labels, informative count, snapshot checksum.
- Aggregate: missing shard, partial timeout, dedup baseline, goal guard, validated selected count.
- CI: compileall, unit/integration tests cũ và mới, actionlint, real-data smoke, resume replay, pilot 50. Không báo PASS khi chưa chạy.

## 15. Merge và bàn giao

1. Branch từ main; commits riêng screening/cache, estimator/ranking, pilot adapter, workflow/tests/docs.
2. Tests và evidence; review diff không đổi retrieval/graph protocol ngoài phạm vi.
3. Screening thật, freeze ranking, pilot 50, cập nhật readiness gate. Code có thể merge khi tests pass và ghi giới hạn; full expansion chờ scale gate PASS.
4. PR main, review CI, merge không force-push, xác nhận HEAD và smoke parity.
5. Commit manifests nhỏ, docs, artifact references/checksums; raw snapshots/vector DB ngoài Git.
6. Khi đạt goal: freeze tag/dataset, repo-level train/val/test split, kiểm clone/temporal leakage và ground truth limitations.

### Definition of done

- [x] 1.400 candidates có screening status/provenance.
- [x] Ranking có confirmed count, expected yield, uncertainty, cost.
- [x] Cache handoff validate, bảo toàn dữ liệu.
- [x] Top 50 pilot freeze và chạy thật, báo cả zero-raw và zero-selected repo.
- [x] Scale gate HOLD dựa trên raw và selected productivity; không mở full.
- [x] Tests, CI, docs, PR, main parity xác nhận (154 tests; pilot baseline parity).
- [ ] Full expansion theo batch đến 1.000 selected unique issues nếu đủ điều kiện.

**Giới hạn:** Các threshold, score và budget screening là quyết định thiết kế cần kiểm chứng bằng pilot. Trạng thái triển khai và bằng chứng cập nhật ở mục 0; không coi các threshold là kết quả đã kiểm chứng.
