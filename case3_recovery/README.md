# Case 3 reverse recovery — SweRank master-v2

**Local + branch audit and Cloudflare Gemini workflow:** see [RUN_LOCAL.md](RUN_LOCAL.md). This supersedes the generic provider setup and three-test status below. Both verified snapshots and verified immutable GitHub source blobs are supported. The 588-row manifest remains frozen for provenance; the combined inventory also includes local and historical cases.

**Issue relevance policy (`issue-relevance-v1`):** a structurally valid 1–5-hop path may still be rejected. The teacher must reject a sample when its description does not provide enough information to assess relevance, or when its retained nodes/edges do not explain the reported issue. A short but precise description can pass. Both candidate and final prompts allow selecting nothing. Acceptance requires `description_sufficient=yes` and `issue_relevance=yes`; even a single finalist receives a final relevance review. Existing positive checkpoints require this new check before training. Prompt changes produce distinct cache keys.

Resume the December 18 queue (new/error cases plus independent rechecks of old positive selections), loading credentials from the ignored root `.env`:

```powershell
python case3_recovery/continue_review.py --config outputs/crawl-summary-20261218/progress_config.json --manifest outputs/case3-recovery-20261218/issue-relevance-review/queue.csv --output outputs/case3-recovery-20261218/issue-relevance-review
```

Run this command from the repository root. It uses one worker, resumes completed checkpoints, and stops on persistent 429/authentication failures. `run_progress.json` identifies the active issue or quota pause. CSV exports update after each completed issue: `case3_llm_selected_manual_check.csv` includes legacy/passed/rejected quality states and immutable function, issue and PR links; `case3_training_ready.csv` includes only production paths passing the current policy, structural/source validation and benchmark exclusions. Test/unranked paths remain teacher-only. Rechecking an existing chosen path does not re-enumerate all its alternatives; `review_scope=selected_path_recheck` records that scope. Full reviews still inspect all candidates. Rejection by this gate excludes the existing sample, without establishing that every other possible path is invalid.

Source: `master-quality-report` artifact, Actions run 48825601320, partial report (3494 evaluated; 588 Case 3). `case3_manifest_588.csv` is an actual extracted manifest. 110 issues have a 2–5-edge raw path, 126 only a 1-edge path, 352 have no incoming path in the recorded graph. This is not an LLM acceptance count.

## Run
Python 3.11+; `.env` loading uses `python-dotenv==1.1.0` from `requirements.txt`. Optional GitHub CLI (`gh auth login`) for raw artifacts. The manifest points to 111 distinct run/shard groups. Prefer `inventory_case3.py` and `sync_case3_artifacts.py` from [RUN_LOCAL.md](RUN_LOCAL.md) to reuse local copies and download selected ZIP members. The manifest uses raw `master-shard-*` rather than `master-selected-*`, which may not contain unselected Case 3.

```sh
python download_case3_artifacts.py --manifest case3_manifest_588.csv --output case3_raw
python reverse_case3.py --manifest case3_manifest_588.csv --input case3_raw --output case3_prepared --prepare-only
```

For local shards that do not follow the manifest layout, omit `--manifest` and pass their parent directory. Do not mix distinct graph protocols; conflicts fail closed. To use later crawl results, run against their full raw shards or generate a new manifest. Missing artifact records are explicitly reported when using the frozen manifest.

The default provider is Cloudflare's stored-key Gemini gateway. Set `CF_AIG_TOKEN` in the repository-root `.env`; it is auto-loaded without overriding shell variables. No Google key is needed. See [RUN_LOCAL.md](RUN_LOCAL.md). Alternatively, for PowerShell, from this directory:

```powershell
$env:CLOUDFLARE_ACCOUNT_ID = 'def31e2cf1530789c604bdaa2abbfcf1'
$env:CF_AIG_TOKEN = [System.Net.NetworkCredential]::new('', (Read-Host 'CF gateway token' -AsSecureString)).Password
python reverse_case3.py --manifest case3_manifest_588.csv --input case3_raw --output case3_review
```

Default model: `google-ai-studio/gemini-3.1-pro-preview`. Generic providers remain available with `--provider openai` plus `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`. Issue text and source code are sent to the selected provider. The prompt deliberately hides rank and patch; the teacher sees the target proxy. No live provider tested yet.

## Decisions and outputs
- Reverse DFS enumerates all simple paths with 1–5 real edges, including test paths. Default LLM reviews 1–5; one hop means two nodes and one verified edge. Use `--min-hops 2` for the historical protocol. No cosine pruning; `--max-paths 0` means exhaustive. Explicit nonzero cap marks incomplete. Full source must come from a SHA256-checked snapshot or a verified GitHub blob at the base commit. Unverified excerpts cannot be accepted. Code is never executed.
- LLM selects a suffix ending at target, rejects or abstains. Internal node removal is represented by separately enumerated paths with actual shortcut edges. Score >=80 and per-edge evidence required; 80 is an initial heuristic, not calibrated. All accepted unique paths enter a bounded tournament; group order can affect the winner. Default batch=4; `--max-chars` is a request-size guard, not a tokenizer limit. Errors cannot become accepted paths. Cache is keyed by provider, model, prompt, payload and version. API response cache persists on reruns; output reports are rebuilt. Preserve manual edits separately before rerunning.
- `results.json`, `summary.json`, `manual_review.csv`, per-issue `candidates.jsonl`, `reviews.jsonl`, `accepted.json`, `final_decisions.json` and `llm_cache.sqlite`. Output must be outside input. Paths are forward caller→callee and include exact commit links in selected output. Test/unranked paths marked teacher-only; all reverse paths are oracle-derived. Do not feed target/rank/patch teacher metadata to student as features. Ground truth is a single modified function proxy, not causal proof.
- Original 4-edge Top-10 Case 3 label is preserved; 5-edge analysis is separate. No automatic negative labels for rejected paths or missing graph edges. Manual check fix validity, issue ambiguity, graph scope, query truncation and alternate retrieval before diagnosing model failure. Actual crawl protocol in report uses a 2048-token embedding cap, despite no arbitrary 3000-character query truncation.

## Test status
`python -m unittest -v` passed three synthetic tests: cycle-safe path enumeration, suffix/edge validation, and end-to-end mock LLM recovery with verified snapshot. Real prepare-only smoke run on run 48825601320 raw shard 9 found Chaos #432 (target rank 82, incoming full 0). No real LLM calls; not all 111 raw artifact groups downloaded or verified here. `case3_manifest_588.csv` covers the partial report, not future crawl results.
