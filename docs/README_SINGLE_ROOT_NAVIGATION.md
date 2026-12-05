# Single-root graph navigation dataset

## Goal
Collect approximately 2,000 unique branching structural proxy paths, not 2,000 verified causal chains. Target hop counts 1/2/3/4/5 = 500/600/500/300/100 (soft quotas). Report actual counts, unique issues, repositories, decision groups, positive/negative/ambiguous candidates and rejected cases. Never duplicate paths to meet quotas.

## Eligibility and leakage
- Closed issue linked to merged bug-fix PR; exactly one existing production Python function edited; reject changes outside that function except tests/docs. Require review of bug-fix classification and patch completeness. No LLM target filtering.
- Checkout PR base SHA; graph V2 typed static call edges; code and query from pre-fix state. Issue title/body without hard 3000-character query clipping; report tokenizer truncation. Verify issue text history when possible (current body may have post-fix edits).
- Fail closed on benchmark repository manifest (SWE-bench family and LocBench); extend with other evaluation repositories and aliases before publication. Exclude forks and deduplicate issue/PR identities.
- ET1: SweRankEmbed-Small top 10 production functions. ET2: existing test entry on base SHA only; report separately. New tests in fix PR are not inference seeds.
- Case 1 = target in top 10, 0 hop for evaluation even if auxiliary paths exist. Case 2 = target outside top 10 but reachable within 5 directed hops; Case 3 = otherwise. Reverse recovery is teacher-only, not inference success.

## Path and decision labels
- Enumerate bounded shortest paths of 1–5 hops, preserving edge directions and evidence. Reverse BFS may identify auxiliary ancestors, tagged oracle-only when not retrieved.
- Require a real competitive decision: at least one shortest successor and one alternative successor not on a shortest path. Multiple shortest successors are positive; longer reachable alternatives are ambiguous. Unreachable in the static graph is only a weak negative. Report missing edges and resolution limitations.
- Deduplicate by repo, issue, base SHA, target and ordered nodes; group decisions by issue/current function (or path prefix for history-conditioned models). Cap per issue to prevent dominance, prefer diverse hops and unique decisions.
- Save issue/PR URLs, base SHA, target, ordered function IDs and source links, entry source/rank, edge evidence, candidate code/features, teacher distances/labels separately from observable features.
- Keep raw cases and failures, checkpoint per repo, aggregate shards; report shortfall rather than silently relaxing gates.

## Training
Freeze SweRankEmbed-Small; train logistic/LambdaMART baselines then MLP listwise multi-positive ranker + optional distance/value and target-marking heads. Mask ambiguous alternatives. Teacher distances, target IDs and patch information are never input features. Split by repository, keep all issue paths together; use fixed validation/test sets and learning curves (500/1000/2000 paths). Compare retrieval-only, BFS and semantic best-first at equal function-inspection budget (10/25/50/100). Report Success@B, recall, cost, per-hop results and graph reachability ceiling.

## Running
The existing ET1 workflow is a legacy baseline, not compliant with all criteria above. The new collector/workflow must explicitly implement full-query retrieval, V2 graph, branching and teacher-only auxiliary paths. Use GitHub Actions artifacts and check final summaries before claiming collection success. Suggested initial budget: 100–200 linked PRs per repo, up to 30–50 accepted issues per repo, 20 shards; adjust to API and runner quotas. The path goal is not a guaranteed yield.
