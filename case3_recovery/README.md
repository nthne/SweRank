# Case 3 reverse recovery — SweRank master-v2

Source: `master-quality-report` artifact, Actions run 48825601320, partial report (3494 evaluated; 588 Case 3). `case3_manifest_588.csv` is an actual extracted manifest. 110 issues have a 2–5-edge raw path, 126 only a 1-edge path, 352 have no incoming path in the recorded graph. This is not an LLM acceptance count.

## Run
Python 3.10+ (standard library only). Optional GitHub CLI (`gh auth login`) for raw artifacts. The manifest points to 111 distinct run/shard groups. Raw artifacts can be large or expired; do not download all automatically if you already have local copies. Place copies under `case3_raw/<run_id>/<raw_artifact>/` (preserve repository/snapshot layout). The manifest uses raw `master-shard-*` rather than `master-selected-*`, which may not contain unselected Case 3.

```sh
python download_case3_artifacts.py --manifest case3_manifest_588.csv --output case3_raw
python reverse_case3.py --manifest case3_manifest_588.csv --input case3_raw --output case3_prepared --prepare-only
```

For local shards that do not follow the manifest layout, omit `--manifest` and pass their parent directory. Do not mix distinct graph protocols; conflicts fail closed. To use later crawl results, run against their full raw shards or generate a new manifest. Missing artifact records are explicitly reported when using the frozen manifest.

When a provider is selected, set `LLM_API_KEY`, `LLM_BASE_URL` (OpenAI-compatible API base URL including version if required, e.g. ending in `/v1`), and `LLM_MODEL` in your local environment or a secret manager. Do not commit or paste a key into chat. For PowerShell:

```powershell
$env:LLM_BASE_URL = '<provider-base-url>'
$env:LLM_MODEL = '<provider-model-id>'
# Set LLM_API_KEY securely in your environment or secret manager first.
python reverse_case3.py --manifest case3_manifest_588.csv --input case3_raw --output case3_review
```

The provider must implement `/chat/completions` and JSON-object response format. Issue text and source code are sent to the selected provider. Check its data policy. The prompt deliberately hides rank and patch; the teacher sees the target proxy. No live provider tested yet.

## Decisions and outputs
- Reverse DFS enumerates all simple paths with 1–5 real edges, including test paths. Default LLM reviews 2–5; `--min-hops 1` is optional. No cosine pruning; `--max-paths 0` means exhaustive. Explicit nonzero cap marks incomplete. Full snapshot is SHA256-checked; code excerpts without full verified source cannot be accepted. Code is never executed.
- LLM selects a suffix ending at target, rejects or abstains. Internal node removal is represented by separately enumerated paths with actual shortcut edges. Score >=80 and per-edge evidence required; 80 is an initial heuristic, not calibrated. All accepted unique paths enter a bounded tournament; group order can affect the winner. Default batch=4; `--max-chars` is a request-size guard, not a tokenizer limit. Errors cannot become accepted paths. Cache is keyed by provider, model, prompt, payload and version. API response cache persists on reruns; output reports are rebuilt. Preserve manual edits separately before rerunning.
- `results.json`, `summary.json`, `manual_review.csv`, per-issue `candidates.jsonl`, `reviews.jsonl`, `accepted.json`, `final_decisions.json` and `llm_cache.sqlite`. Output must be outside input. Paths are forward caller→callee and include exact commit links in selected output. Test/unranked paths marked teacher-only; all reverse paths are oracle-derived. Do not feed target/rank/patch teacher metadata to student as features. Ground truth is a single modified function proxy, not causal proof.
- Original 4-edge Top-10 Case 3 label is preserved; 5-edge analysis is separate. No automatic negative labels for rejected paths or missing graph edges. Manual check fix validity, issue ambiguity, graph scope, query truncation and alternate retrieval before diagnosing model failure. Actual crawl protocol in report uses a 2048-token embedding cap, despite no arbitrary 3000-character query truncation.

## Test status
`python -m unittest -v` passed three synthetic tests: cycle-safe path enumeration, suffix/edge validation, and end-to-end mock LLM recovery with verified snapshot. Real prepare-only smoke run on run 48825601320 raw shard 9 found Chaos #432 (target rank 82, incoming full 0). No real LLM calls; not all 111 raw artifact groups downloaded or verified here. `case3_manifest_588.csv` covers the partial report, not future crawl results.
