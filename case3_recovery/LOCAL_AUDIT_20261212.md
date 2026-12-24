# Local + branch Case 3 audit - 2026-12-12

Base branch: `experiment/case3-reverse-recovery`, commit `8379da6`.

## Coverage

| Source | Unique Case 3 issues |
|---|---:|
| Frozen branch manifest, report run 48825601320 | 588 |
| Local raw before recovery | 134 |
| Overlap of local raw and frozen manifest | 36 |
| Additional local raw | 98 |
| Historical primary report, instructor cases recovered from run 47298393186 | 4 |
| Deduplicated union | **690** |

The union contains **307 repositories** and **690 distinct repository/issue pairs**. Original local raw had 156 copies of 134 issues; copies are not additional cases. All 690 now have usable issue/graph/ranking metadata. Scan errors and classification conflicts: zero. Provenance and historical variants remain in `inventory-final/inventory.json`; exact manifest run/shard locators take precedence over conflicting old graph copies.

The original frozen report is partial (3,494 evaluated issues); these numbers describe the frozen branch plus available local/history data, not an ever-changing live crawler total.

## Recovery preparation

All 110 missing branch artifact groups and one historical group were recovered. Two compatible local records supplied the remaining branch cases; no need to fetch their whole groups again. Raw artifacts are read with HTTPS Range; selected ZIP members pass CRC. Full ZIP digest is recorded, not claimed verified in Range mode. Full source for the required paths comprises **1,149 files**, all fetched or reused successfully, checked against Git blob hashes at base commits and local SHA256. Available snapshot archives are also verified before use.

Final structural counts from all 690 real graphs:

| Structural result | Issues |
|---|---:|
| At least one 2-5-edge candidate | **142** |
| Only 1-edge candidates | 149 |
| No incoming path | 399 |

The 142 recoverable issues contain **2,159** distinct 2-5-edge candidate paths: 1,227 at two hops, 351 at three, 268 at four and 313 at five. There are 795 production paths and 1,364 test/unranked paths; 122 issues have at least one production path and 20 only test/unranked paths. All 588 frozen-manifest multi-hop counts match the recomputed graphs exactly.

Additional diagnostic signals: 97 queries exceed the 2,048-token embedding cap, 171 targets rank 11-20, 390 issues have suspected unresolved call sites (name matches are not proof), and one issue has a Top-10 production entry at exactly five hops.

See `outputs/case3-recovery-20261212/prepared/summary.json`. These are candidate trajectories, not LLM acceptance. Gemini was not called because the gateway token has not been provided. No token is stored in code, prompts, manifests, reports or cache.

## Representative cases

| Case | Evidence | Manual focus |
|---|---|---|
| [Sentry #1234](https://github.com/getsentry/sentry-python/issues/1234), [PR #7911](https://github.com/getsentry/sentry-python/pull/7911) | Issue is about ThreadPoolExecutor exceptions; PR changes an MCP span attribute. Its only closing reference to #1234 is hidden in an HTML template comment. Target rank 571. | **Verified wrong fix linkage / ground-truth noise**, not evidence of an embedding failure. Recommend excluding the pairing after reviewer confirmation. |
| [GQL #101](https://github.com/graphql-python/gql/issues/101), [PR #111](https://github.com/graphql-python/gql/pull/111) | Reproduction uses AIOHTTPTransport; the PR explicitly limits its fix to websockets and modifies WebsocketsTransport._send_query. Rank 43. | Possible mismatch between reproduction and target scope; inspect alternate manifestations before deciding noise. |
| [Bermuda #612](https://github.com/agittins/bermuda/issues/612) | Max-radius complaint, target rank 11, query 191/2048 tokens; three reverse paths of 2-5 hops. | Validity of radius target and useful entry; Top-20 ablation isolates the Top-10 cutoff. |
| [ImageIO #810](https://github.com/imageio/imageio/issues/810) | Short reproducible imageio.v3.imwrite TIFF error; LegacyPlugin.write rank 39; zero incoming edges. | Inspect dynamic plugin dispatch and missing graph edges. Similar method names elsewhere are not proof of a caller. |
| [Netflix plugin #1655](https://github.com/CastagnaIT/plugin.video.netflix/issues/1655) | Target rank 546; a Top-10 production entry exists at exactly five edges, beyond the original four-edge budget. | Verified structural depth limit; manually check the issue relevance of the route before labeling it useful. |
| [Web3.py #3081](https://github.com/ApeWorX/web3.py/issues/3081) | async_lock appears in the query; rank 734; query 2449/2048 tokens; 48 multi-hop candidates. | Check whether the mention survives truncation; compare clean/chunked query and lexical/hybrid retrieval. |
| [python-tabulate #124](https://github.com/astanin/python-tabulate/issues/124) | Target rank 20; 246 multi-hop candidates in the frozen manifest. | Many utility/test paths may be irrelevant; select issue-specific edges and entry. |
| [APScheduler #1103](https://github.com/agronholm/apscheduler/issues/1103) | Target rank 13; query 3643/2048 tokens. | Cutoff and truncation are both plausible; verify scheduler timing semantics. |
| [Chaos #432](https://github.com/Chaosthebot/Chaos/issues/432) | API.__call__ rank 82, no incoming edge. | Dynamic dispatch can explain absent paths; no automatic noise label. |

Full issue-first packets, pre-fix source, Top-10, candidate paths and immutable links: `outputs/case3-recovery-20261212/manual/MANUAL_CASES.md`.

Only the Sentry linkage defect above is verified here; the other diagnoses are review hypotheses. Low rank cannot distinguish a bad label, query truncation, graph incompleteness or embedding failure. A retriever claim needs validated target/entry and matched-snapshot retrieval ablations. Rejected/unknown paths must not become automatic hard negatives.

## Code and validation

`reverse_case3.py` supports the combined inventory and Cloudflare stored-key Gemini, exhaustive reverse paths up to five real edges, model-selected suffixes, per-edge evidence, strict path/source validation, cached responses and resumable reruns. Invalid model decisions are removed from cache so a rerun can retry them. The 80-point threshold is an uncalibrated initial heuristic; selected paths remain oracle-derived auxiliary examples.

`fixing_issues()` now ignores HTML comments, preventing the Sentry template defect in future crawls. Frozen artifacts and original labels remain unchanged for audit.

Validation: 11 recovery/client/source/ZIP/report-lock tests, 7 ET1/parser tests, 8 master-v2 tests passed (26 total), plus real full-data preparation. No live Gemini acceptance or cost measurement has been performed. See [RUN_LOCAL.md](RUN_LOCAL.md) for token setup and commands.
