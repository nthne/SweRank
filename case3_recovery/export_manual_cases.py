#!/usr/bin/env python3
"""Export issue-first review packets with original ranks, paths and immutable links."""
import argparse
import json
from pathlib import Path
from urllib.parse import quote
from reverse_case3 import read

EXAMPLES = [
    ('getsentry/sentry-python',1234,'GROUNDTRUTH_NOISE: verified PR #7911 only references #1234 inside an HTML template comment; actual change removes an MCP span attribute, unrelated to ThreadPoolExecutor. Exclude this pairing after manual confirmation.'),
    ('graphql-python/gql',101,'POSSIBLE_LABEL_SCOPE_MISMATCH: issue reproduction uses AIOHTTPTransport; PR #111 says it fixes #101 for websockets and modifies WebsocketsTransport only. Check whether this is an alternate manifestation or wrong target for the supplied reproduction.'),
    ('agittins/bermuda',612,'BUDGET_THRESHOLD / RETRIEVER_MISS candidate: target rank 11, query only 191 tokens; no query truncation. Check max-radius logic and compare Top-20 with Top-10 under the same graph.'),
    ('imageio/imageio',810,'GRAPH_MISSING_EDGE candidate: issue supplies a short imageio.v3.imwrite TIFF reproduction, target is LegacyPlugin.write, no recorded incoming edge. Follow dynamic plugin dispatch manually; name-only matches to other write methods are not evidence.'),
    ('castagnait/plugin.video.netflix',1655,'DEPTH_LIMIT: a production Top-10 entry reaches the target at exactly 5 edges; the original Case3 baseline permits only 4. Target rank 546 alone cannot establish an embedding failure. Verify whether that five-edge route is issue-relevant.'),
    ('apeworx/web3.py',3081,'QUERY_TRUNCATION / RETRIEVER_MISS candidate: target name async_lock occurs in the query, rank 734. Inspect where that name falls relative to the actual 2048-token cap; compare clean/chunked query and lexical retrieval.'),
    ('astanin/python-tabulate',124,'PATH_NOISE candidate: many reverse trajectories share a normalization utility. Verify the issue-specific entry and every edge; compare production callers and test-only callers.'),
    ('agronholm/apscheduler',1103,'BUDGET_THRESHOLD / SEMANTIC_GAP candidate: target rank 13. Verify scheduler timing symptoms and whether a short reverse entry is useful without oracle target knowledge.'),
    ('chaosthebot/chaos',432,'GRAPH_MISSING_EDGE candidate: target API.__call__ is a dynamic dispatch hook with no recorded incoming edge; absence of a static path does not establish label noise.'),
]


def export(inventory, prepared, output):
    rows=read(inventory);bykey={(r['repo'].lower(),int(r['issue_number'])):r for r in rows}
    output.mkdir(parents=True,exist_ok=True)
    table=['# Case 3: representative manual checks','',
           'Counts below are structural candidates, not LLM acceptance. Review issue before PR/patch. A modified function is a target proxy, not causal proof.','',
           '| Issue | Target rank | Query / cap | Min hops | Eligible paths | Incoming | Review hypothesis |',
           '|---|---:|---:|---:|---:|---:|---|']
    for repo,number,hypothesis in EXAMPLES:
        row=bykey.get((repo,number))
        if not row or not row.get('source_dir'):continue
        iid=row['instance_id'];directory=Path(row['source_dir']);issue=read(directory/'issue.json')
        result=read(directory/'result.json');ranking=read(directory/'ranking.json')
        analysis_path=prepared/'issues'/f'{iid}.json'
        analysis=read(analysis_path) if analysis_path.is_file() else {}
        minimum=int(analysis.get('min_hops',2))
        hops=analysis.get('hop_counts',{});count=sum(int(v) for k,v in hops.items() if minimum<=int(k)<=5)
        name=repo.replace('/','__')+'-'+str(number)+'.md'
        table.append(f"| [{repo} #{number}]({name}) | {result['target_rank']} | {result.get('query_tokens')} / {result.get('model_max_tokens')} | {minimum} | {count} | {analysis.get('incoming_full',result.get('incoming_full'))} | {hypothesis} |")
        lines=[f'# {repo} #{number}','',f"Issue: {issue['issue_url']}",'',
               '## Issue text (read first)','',issue['query'],'',
               '## Structural evidence','',
               f"Target: `{issue['target']}`; rank {result['target_rank']}; base `{issue['base_commit']}`.",'',
               f"Reverse hop counts: `{json.dumps(hops)}`. Preparation status: `{analysis.get('status','not_prepared')}`.",'',
               f"Query tokens / embedding cap: {result.get('query_tokens')} / {result.get('model_max_tokens')}.",'',
               'Top-10 retrieved production functions:','']
        lines.extend(f'{rank}. `{node}` (similarity {score:.6f})' for rank,(node,score) in enumerate(ranking[:10],1))
        context_path=prepared/iid/'issue_context.json'
        if context_path.is_file():
            context=read(context_path);nodes={n['id']:n for n in context['nodes']}
            target=nodes[issue['target']]
            link=f"https://github.com/{repo}/blob/{issue['base_commit']}/{quote(target['path'])}#L{target['start_line']}-L{target['end_line']}"
            lines+=['','## Pre-fix target source','',f"[Immutable source]({link}); verification: `{target['source_quality']}`.",'','```python',target['source'],'```','',
                    '## Example reverse candidates (not selected by LLM)','']
            candidate_file=prepared/iid/'candidates.jsonl';shown=0
            for line in candidate_file.read_text(encoding='utf8').splitlines():
                candidate=json.loads(line)
                if candidate['hops']<minimum:continue
                lines.append(f"- {candidate['hops']} hops: `"+' -> '.join(candidate['nodes'])+'`');shown+=1
                if shown==4:break
            if not shown:lines.append(f'No candidate with {minimum}–5 edges exists in the recorded graph.')
        lines+=['','## Hypothesis and manual labels','',hypothesis,'',
                f"PR (read after issue): {issue['pr_url']}",'',
                'Record: fix linkage valid? target causal? useful entry? missing/dynamic edge? query truncation? alternate retriever result? confidence and evidence.','',
                'Manual label: ______; reviewer: ______; evidence: ______.','']
        (output/name).write_text('\n'.join(lines),encoding='utf8')
    table+=['','Tags may overlap: GROUNDTRUTH_NOISE, PATH_NOISE, RETRIEVER_MISS, QUERY_TRUNCATION, GRAPH_MISSING_EDGE, SEMANTIC_GAP, BUDGET_THRESHOLD, DEPTH_LIMIT, INSUFFICIENT_EVIDENCE.','',
            'A retriever diagnosis requires valid issue–fix linkage and ground truth, a confirmed useful entry/path, and matched-snapshot comparisons with BM25/hybrid/cleaned query/Top-20 or an alternate embedding model. Low rank alone is insufficient.','']
    (output/'MANUAL_CASES.md').write_text('\n'.join(table),encoding='utf8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory',type=Path,required=True);parser.add_argument('--prepared',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();export(args.inventory,args.prepared,args.output)
