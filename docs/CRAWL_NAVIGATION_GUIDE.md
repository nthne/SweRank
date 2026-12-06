# Vận hành navigation dataset

Pipeline hiện có: **restore → inventory → backlog → selected → report → discovery → pilot/expansion**. Mỗi sample được đếm theo `(repository ID, issue number)`. Selection giữ mọi production path hợp lệ 1–4 hops; canonical ưu tiên entry rank, hop count, node sequence và path ID. Đây là structural proxy, chưa xác minh causal ground truth.

## Môi trường

Collector/model chạy bằng Python 3.11, CPU torch 2.6.0, sentence-transformers 3.4.1, transformers 4.51.3, einops, numpy, requests. Unit tests chỉ cần numpy; benchmark builder cần datasets và huggingface_hub. Dùng model revision trong frozen `model_revision.txt`; không thay revision hoặc token budget khi resume. Model phải có sẵn trong cache hoặc tải được từ Hugging Face.

GitHub CLI phải đăng nhập bằng cơ chế chính thức. Collector dùng biến môi trường `GITHUB_TOKEN`; Actions lấy từ secret `SWERANK_CRAWL_TOKEN`. Không đưa giá trị token vào lệnh, log hay Git. Artifact raw/snapshots/vector DB nằm ngoài Git, các thư mục `dataset/`, `outputs/`, `out/`, `restore/` và `work/` được ignore.

## Restore và reconcile

Tải frozen input và từng final shard vào thư mục riêng:

```bash
gh run download 47298393186 -R nthne/SweRank -n master-input -D work/frozen
gh run download 47298393186 -R nthne/SweRank -p 'master-shard-*' -D dataset/raw
python src/collect/crawl_navigation.py inventory \
  --raw dataset/raw --candidates work/frozen/candidates.txt --output dataset/manifests
```

Inventory hợp nhất collection hoàn chỉnh, partial checkpoint, PR audit và orphan issue; không lấy folder name làm identity. Một issue chỉ dùng PR merge sớm nhất **trong tập đã quan sát**. Các bản sao cùng canonical instance được ưu tiên bản validated; PR muộn hơn không thay thế canonical PR đang pending. Metadata khác nhau cho cùng instance bị báo lỗi; frozen issue row hợp lệ được giữ khi collection row cũ khác metadata.

Đọc `backlog_baseline.json`, `inventory_errors.json` và `pending_issues.jsonl` trước khi chạy. `raw_unique = evaluated_unique + pending_unique`. Con số 301 trong kế hoạch chỉ là baseline lịch sử, không phải số issue được hardcode. Inventory có CSV, danh sách completed scope/partial/inspected/with issues/no eligible/unstarted và provenance. `completed_scope` chỉ xác nhận phạm vi hữu hạn của collection; không đồng nghĩa đã quét hết lịch sử repository. `selected` để trống khi chưa cung cấp selected view.

## Backlog không crawl PR mới

```bash
python src/collect/crawl_navigation.py backlog --raw dataset/raw \
  --pending dataset/manifests/pending_issues.jsonl
```

Lệnh hỗ trợ toàn bộ shard root và pending manifest toàn cục. Bỏ `--pending` để tự reconcile lại. `--max-new-issues N` giới hạn số evaluation thành công trong mỗi shard/attempt. CLI trực tiếp của collector cũng có `--backlog-only` với toàn bộ config legacy, cap 100 và token budget 2048.

Backlog không gọi `repo_collect`, discovery hay scan PR; không ghi collection complete hoặc `shard_complete.json`. Snapshot đã kiểm checksum được ưu tiên; khi cần phục hồi sẽ checkout đúng SHA, không dùng HEAD. Graph cache được key theo SHA và extractor digest; embedding SQLite theo exact input/model/prompt/token config, float32 normalized. Full query/source vẫn giữ nguyên.

Theo dõi `backlog_status.json`, `backlog_retry.jsonl` và `progress_snapshot.json`. `BACKLOG_COMPLETE` chỉ khi mọi canonical pending đã có kết quả hợp lệ. Timeout là `PARTIAL`; lỗi evaluation là `FAILED` với failure/retry record. Counter initial/completed được giữ qua các chunk của cùng backlog. Heartbeat mỗi phút, upload metrics khoảng 5 phút trong Actions.

## Selection và report local

```bash
python src/collect/crawl_navigation.py select \
  --raw dataset/raw --selected dataset/selected-v1
python src/collect/crawl_navigation.py report --raw dataset/raw \
  --selected dataset/selected-v1 --output dataset/reports-v1 --expected-shards 20
python src/collect/crawl_navigation.py inventory --raw dataset/raw \
  --selected dataset/selected-v1 --output dataset/manifests-v1
```

Selected output phải chưa tồn tại và nằm ngoài raw. Selector dùng staging rồi rename; lỗi integrity khiến exit nonzero, ghi `<selected>.selection_errors.json`, không publish một selected view dở dang. Nó kiểm identity, graph/ranking, production corpus, snapshot SHA/checksum, gzip/path counts và enumeration so với graph. Pending chưa có result được giữ trong backlog; result đã publish nhưng hỏng khiến selection thất bại.

Output có `selected_issues.csv`, `selected_paths.jsonl`, `canonical_paths.jsonl`, summary, checksums, per-issue metadata, snapshot, `selected_paths.json`, `selected_decision_features.json` và `selected_teacher_labels.json`. Teacher distance/target không nằm trong model features. Label: 1 khi giảm shortest distance một bước; 0 khi unreachable; null khi reachable nhưng không phải shortest next hop. `informative_training_issues` chỉ đếm issue có cả positive và negative candidate.

Report thiếu shard vẫn ghi `PARTIAL` và danh sách `missing_shards`. `canonical_selected` là progress projection; chỉ `selected_unique_issues` từ view đã materialize mới là số selected được công bố. Report không có `--selected` để các metric materialized là null.

## Manual workflow và artifacts lớn

`master-navigation-v2.yml` chỉ chạy bằng `workflow_dispatch`, không crawl khi push/merge. Mode:

| Mode | Phạm vi |
|---|---|
| `smoke` | Restore shard 0, replay một issue trong output riêng |
| `backlog` | Restore 20 shards, chỉ evaluate saved pending, cap legacy 100 |
| `full` | Resume collection legacy trong phạm vi frozen cũ |
| `expansion` | Batch riêng, quota 10 unique issues/repo, mỗi chunk tối đa 10 evaluations mới/shard |

```bash
gh workflow run master-navigation-v2.yml -R nthne/SweRank \
  --ref YOUR_REVIEWED_BRANCH -f mode=backlog \
  -f input_run=47298393186 -f primary_run=47298393186
```

Workflow phải được GitHub đăng ký trước; chưa có trên default branch thì dùng cơ chế CI của repository hoặc local CLI. Backlog và replay đã được dispatch thật; xem evidence ở cuối tài liệu.

Default chỉ restore primary mới nhất. `secondary_run`/`checkpoint_run` mặc định rỗng, chỉ dùng khi primary thiếu/hỏng. Restore kiểm coverage của mọi assigned candidate; thiếu source shard không được biến thành backlog rỗng. Khác token budget/model/cap/protocol phải báo riêng, không gộp. Sau mỗi run, dùng run ID mới nhất làm primary, giữ nguyên frozen input của batch. Không xóa artifact cũ hoặc chạy hai full workflows cùng scope.

Resume một shard bằng `-f 'shards=[12]'`. Chỉ cho phép các run đồng thời có unfinished shard scopes không giao nhau. Khi checkpoint mới chỉ chứa shard đang resume, truyền `-f index_run=FULL_INDEX_RUN` để aggregate lấy đủ các indexes còn lại; input này mặc định bằng `primary_run`. Merge indexes yêu cầu tập frozen identities/row hashes không đổi và không mất/thay kết quả đã validated. Partial run vẫn giữ artifacts và exit failure ở bước completeness, không được xem là mất checkpoint.

Run dài có thể xuất hơn 300 heartbeat artifacts. Restore input dùng exact artifact name; aggregate dùng REST pagination và tải index ID trực tiếp bằng official artifact client, kiểm digest. Không dùng pattern listing bị giới hạn để kết luận thiếu shard hoặc tải một tập indexes dở dang.

Mỗi runner tạo `master-shard-N` (raw), `master-selected-N` (training subset) và `master-index-N` (nhỏ). Aggregate chỉ tải indexes, dedup canonical toàn cục và ghi `master-quality-report`; không tải lại toàn bộ 20 raw shards. CSV global có cột artifact và path; tải mỗi selected artifact vào thư mục riêng. `run_id` trong `unique_issues.jsonl` xác định run sở hữu artifact, kể cả baseline từ batch trước. Missing/failed shard không được trình bày là dataset hoàn tất.

## Discovery và freeze expansion

Chỉ bắt đầu sau khi backlog report có `backlog_pending=0`, đủ shard, không có integrity errors và selected goal chưa đạt. Build exclusions từ đủ sáu benchmark, pin revisions; union manifest trước và resolve repository IDs/aliases. Không resolve được nguồn/identity bắt buộc thì dừng.

```bash
python src/collect/build_benchmark_exclusions.py \
  --revisions work/benchmark_revisions.json --extra work/frozen/exclusions.json \
  --resolve-identities --output dataset/manifests/benchmark_exclusions.json
python src/collect/crawl_navigation.py discover \
  --exclusions dataset/manifests/benchmark_exclusions.json \
  --inventory dataset/manifests/inventory.csv --frozen-candidates work/frozen/candidates.txt \
  --count 1000 --reserve 400 --output dataset/discovery-001
```

Search chia star range, tiếp tục chia created date/size khi query vượt 1.000 kết quả; audit query/page/thời điểm, không chấp nhận `incomplete_results`. Filter: Python/public/non-fork/non-archived/non-disabled/has issues/stars ≥100/size ≤150000 KB. Loại benchmark theo tên/ID/alias và repo đã inspect/assigned; partial repos vào resume queue. Cung cấp `--frozen-candidates` để loại mọi assignment của danh sách đó. Nếu không cung cấp, repo `unstarted` trong inventory có thể được dùng cho expansion; policy này được ghi trong metadata. Sampling hiện ưu tiên star partitions, có topics/domain metadata; không phải unbiased benchmark hoặc thuật toán cân bằng domain.

Output candidate names/URLs, reserve, metadata CSV/JSONL, audit, SHA256 và số lượng thực. Kết quả thiếu quota được ghi `PARTIAL`, exit nonzero; không bịa đủ 1.000 repo.

Workflow `navigation-discover.yml` thực hiện gate → pin/union/resolve → discovery → freeze. Dispatch với `backlog_run` trỏ tới **run mới đã có compact report**, không trỏ trực tiếp vào report legacy chưa reconcile:

```bash
gh workflow run navigation-discover.yml -R nthne/SweRank \
  --ref YOUR_REVIEWED_BRANCH -f backlog_run=BACKLOG_RUN -f batch_id=expansion-001 -f count=1000
```

Workflow xuất `master-input`, `navigation-baseline` và `navigation-discovery-audit`. Có thể tạo frozen input local bằng `prepare_navigation_expansion.py --help`. Frozen batch có cap 10, pinned model revision, candidate checksum, provenance và baseline selected count. Không restore cap 100 vào cap 10.

Trước khi workflow được đăng ký trên main, integration branch có trigger push giới hạn đúng file `manifests/navigation-operations/discovery-request.json`. File ghi `backlog_run`, `batch_id`, `count`; cùng quality gates như dispatch. Push/merge thông thường không khởi động discovery.

## Pilot, expansion và điều kiện dừng

Pilot dùng manifest riêng 20–50 repo chọn từ frozen discovery candidates; `prepare_navigation_pilot.py` kiểm parent input run, candidate digest và identity/metadata trước khi tạo batch. Truyền `-f pilot_manifest=manifests/navigation-pilot-001/pilot.json` vào fresh expansion (`primary_run=0`). Khi resume, giữ nguyên input pilot đã freeze và bỏ `pilot_manifest`. Giữ 20 shards/max-parallel 4 ban đầu, request interval 4 giây và chunk bounded. Repo đạt quota ghi `quota_reached`, không ghi đã scan hết lịch sử. Duplicate PR không tăng unique issue quota; dừng ngay khi issue thứ 10 được thêm.

Fresh expansion lấy input từ discovery run và dùng `primary_run=0` để tạo protocol mới:

```bash
gh workflow run master-navigation-v2.yml -R nthne/SweRank \
  --ref YOUR_REVIEWED_BRANCH -f mode=expansion -f input_run=DISCOVERY_RUN -f primary_run=0
```

Resume cùng input với `primary_run=LATEST_EXPANSION_RUN`. Aggregate tự union baseline và current batch nếu retrieval/graph/token protocol giống nhau; collection caps khác được giữ trong provenance. Global dedup loại overlap stable IDs. Sau mỗi bounded run, đọc yield, cache metrics, errors, disk/artifact size và selected count. Chỉ tiếp tục/reserve khi chưa đủ 1.000 validated selected issues. Resume expansion có gate kiểm report trước, không tiếp tục sau `goal_reached=true`. Việc dừng được thực hiện ở ranh giới run; các chunk đang chạy được checkpoint/upload đầy đủ.

Local expansion:

```bash
python src/collect/crawl_navigation.py crawl --candidates work/expansion/candidates.txt \
  --exclusions work/expansion/exclusions.json --model-revision MODEL_REVISION \
  --output dataset/raw-expansion/master-shard-0 --max-issues-per-repo 10 \
  --shard-index 0 --shard-count 20 --max-new-issues 10 --baseline-report dataset/reports-latest
```

`--baseline-report` kiểm goal trước attempt; người vận hành cập nhật report giữa các attempts. Không có dịch vụ coordinator tự khởi chạy vô hạn các batch. Chia train/validation/test theo repo ID và kiểm clone/temporal leakage trước khi dùng cho training/evaluation.

## Kiểm chứng đến ngày 06/12/2026 (Asia/Bangkok)

- `python -m compileall -q src/collect`: pass.
- `python -m unittest discover -s tests -v`: 107 tests pass; môi trường local Python 3.14. CI Python 3.11 [47576825860](https://github.com/nthne/SweRank/actions/runs/47576825860) pass tại commit `3ccf231a6cbbd8fd5a39c76845e841685facf347`.
- `actionlint` cho hai workflow mới/cập nhật: pass.
- Smoke dữ liệu thật tại `outputs/resume-inspect/shard0`: 21 raw / 10 evaluated / 11 pending; 2 selected / 8 selected paths / 2 informative issues; 94 file raw giữ nguyên hash. Đây là shard lưu sẵn, không phải toàn primary run và không phải embedding replay.
- Frozen embedding replay thật [47575681570](https://github.com/nthne/SweRank/actions/runs/47575681570) pass: automatic-ripping-machine issue 121, 39 nodes, target rank 1, sai lệch score tối đa `1.0337680578231812e-07`.
- Restore đủ 20 primary shards remote. Full backlog [47542767490](https://github.com/nthne/SweRank/actions/runs/47542767490) hoàn tất 19/20 shards; scoped resume [47574883178](https://github.com/nthne/SweRank/actions/runs/47574883178) hoàn tất thêm 6 evaluations. Đang chạy [47635033260](https://github.com/nthne/SweRank/actions/runs/47635033260) cho 6 issues còn lại; timeout giữ checkpoint.
- Đủ 20 downloaded indexes + monotonic shard-12 checkpoint: 1.622 evaluated / 1.628 raw, 6 pending, 200 selected issues / 348 paths / 164 informative issues; integrity, benchmark overlap và duplicate identities đều 0. Toàn bộ 1.327 evaluations lịch sử còn hợp lệ được đối chiếu không đổi. Exclude riêng 14 issues lịch sử (1 selected) của benchmark repository ID `653589102`; không cộng exclusions vào evaluation failures.
- Log và outputs: `outputs/navigation-all-checks.log`, `outputs/navigation-real-smoke.log`, `outputs/navigation-final-validation-v2/`, `outputs/navigation-ops/`.

Discovery 1.000 repo, pilot 20 repo và merge [PR #4](https://github.com/nthne/SweRank/pull/4) chỉ nghiệm thu sau khi có report global đủ shard/pending 0, artifacts thật và main SHA. Mục tiêu full expansion 1.000 selected vẫn là giai đoạn kế tiếp. Không suy rộng replay hoặc progress projection thành dataset hoàn tất.
