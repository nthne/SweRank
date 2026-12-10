# Graph-scope target repair

Run [48376676028](https://github.com/nthne/SweRank/actions/runs/48376676028) stopped on Jittor issues #665 and #666. Both frozen rows target `python/jittor/build/compile_extern.py/cudnn_major_version`. Collection accepted that path, while the existing graph protocol excludes every `build` directory. The incomplete `target_missing` result was then rejected on every retry.

New collection now applies the graph's existing directory filter before accepting an issue. Historical rows remain immutable. For a historical target in an explicitly excluded directory, analysis emits a complete `target_missing` diagnostic with zero paths and no selected sample. Validation still requires the full production ranking, an absent graph target, matching scope evidence, the exact snapshot checksum, and the actual target callable in that snapshot's source. Unexpected missing targets, partial rankings, invalid archives, and fabricated paths still fail.

The model revision, 2,048-token budget, graph implementation, and 15,000-function quarantine policy are unchanged. `evaluated_unique` includes completed `target_missing` diagnostics; `evaluated_case_distribution` exposes that outcome separately. Such diagnostics never contribute to selected issues or ranking-metric denominators.

`validation.json` records a replay of the original shard-19 artifact with a verified ZIP digest: all 24 raw identities remain, 22 valid results keep their bytes, the two failures become validated diagnostics, and the selected view remains at three issues. The complete local suite passed 199 tests; compileall and actionlint passed.

`resume-request.json` pins the existing preparation and raw checkpoint runs for the next workflow dispatch. Resuming all 20 shards keeps the next controller checkpoint self-contained. No candidate list is rediscovered or reshuffled.

`dispatch.json` is the explicit push-triggered handoff for this repair. The dedicated `navigation-repair-resume.yml` workflow runs only when that file changes on main. It verifies the input digest, checkpoint IDs, repair ancestry, current main head and absence of overlapping runs, then uses its GitHub-managed Actions token to dispatch the evaluation and continuation controller. It reuses an existing dispatch at the same commit on a job retry and uploads receipts. No personal token or credential-helper secret is read by this workflow.

The first continuation job exposed a runner dependency: ripgrep is unavailable on its Ubuntu image. Discovery now falls back to the Python standard library while keeping the inventory, alias and prior-ID exclusions. `controller-handover.json` restarts only that controller, explicitly reviewing evaluation run 48605935725 at commit `a378aaf067b894b04cf330b5383df26b93f0ff55`; it does not dispatch a duplicate crawl.
