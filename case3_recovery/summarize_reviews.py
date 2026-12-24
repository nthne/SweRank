#!/usr/bin/env python3
"""Verify and combine completed review batches; export oracle auxiliary paths."""
import argparse
import collections
from datetime import datetime,timezone
import json
import os
from pathlib import Path

from export_manual_cases import EXAMPLES
from reverse_case3 import read,dump,report


def jsonl(path,rows):
    with path.open('w',encoding='utf8') as stream:
        for row in rows:stream.write(json.dumps(row,ensure_ascii=False)+'\n')


def load_lines(path):
    with path.open(encoding='utf8') as stream:return [json.loads(line) for line in stream if line.strip()]


def summarize(roots,output):
    output.mkdir(parents=True,exist_ok=True)
    rows={};origins={};provenance=[];production=[];teacher=[];rejected=[]
    verdicts=collections.Counter();candidate_count=0;errors=[]
    for root in roots:
        receipt=read(root/'run_finished.json')
        if receipt['status']!='COMPLETE':raise ValueError('Review batch is incomplete: '+str(root))
        batch=read(root/'results.json')
        if len(batch)!=receipt['expected_issues']:raise ValueError('Batch count differs from receipt')
        provenance.append({'review_dir':str(root.resolve()),'receipt':receipt})
        for row in batch:
            iid=row['instance_id']
            if iid in rows:raise ValueError('Duplicate issue across batches: '+iid)
            if read(root/'issues'/f'{iid}.json')!=row:raise ValueError('Checkpoint mismatch: '+iid)
            rows[iid]=row;origins[iid]=root
    ordered=sorted(rows.values(),key=lambda row:(row['repo'].lower(),int(row['issue_number'])))
    for row in ordered:
        iid=row['instance_id'];root=origins[iid]
        if row['status'] in {'no_incoming_path','no_path_at_min_hops'}:continue
        if row['status'] in {'processing_error','incomplete_review','prepared'}:raise ValueError('Unfinished issue: '+iid)
        candidates=load_lines(root/iid/'candidates.jsonl');reviews=load_lines(root/iid/'reviews.jsonl')
        minimum=int(row.get('min_hops',2))
        expected={candidate['id'] for candidate in candidates if minimum<=candidate['hops']<=5}
        if len(reviews)!=len(expected) or {review['id'] for review in reviews}!=expected:
            raise ValueError('Candidate review coverage mismatch: '+iid)
        if any(review['status'] not in {'accept','reject','uncertain'} for review in reviews):
            raise ValueError('Invalid candidate verdict: '+iid)
        candidate_count+=len(reviews);verdicts.update(review['status'] for review in reviews)
        context=read(root/iid/'issue_context.json')
        selected=row.get('selected')
        if not selected:
            rejected.append({'instance_id':iid,'repo':row['repo'],'issue_number':row['issue_number'],
                             'issue_url':row['issue_url'],'pr_url':row['pr_url'],'query':context['issue'],
                             'target_proxy':row['target'],'status':row['status'],'reviews':reviews})
            continue
        path=selected['nodes'];hops=len(path)-1
        nodes={node['id']:node for node in context['nodes']}
        edges={(edge['source'],edge['target']) for edge in context['edges']}
        if (not minimum<=hops<=5 or selected['hops']!=hops or len(set(path))!=len(path)
                or path[-1]!=row['target'] or selected['score']<80
                or selected.get('target_supported')!='yes'
                or len(selected['edge_evidence'])!=hops
                or any((source,target) not in edges for source,target in zip(path,path[1:]))
                or any(nodes[node]['source_quality'] not in {'verified_base_snapshot','verified_base_commit_blob'} for node in path)
                or not any(review['status']=='accept' and review.get('selected_nodes')==path for review in reviews)):
            raise ValueError('Selected path verification failed: '+iid)
        scope='production_auxiliary' if selected['production_path'] else 'teacher_test_or_unranked'
        expected_status='accepted_auxiliary' if selected['production_path'] else 'accepted_teacher_test_or_unranked'
        if row['status']!=expected_status:raise ValueError('Path scope/status mismatch: '+iid)
        pairs=set(zip(path,path[1:]))
        exported={'schema':'case3-selected-oracle-path-v1','instance_id':iid,'repo':row['repo'],
                  'issue_number':row['issue_number'],'issue_url':row['issue_url'],'pr_url':row['pr_url'],
                  'base_commit':row['base_commit'],'query':context['issue'],'target_proxy':row['target'],
                  'nodes':[nodes[node] for node in path],
                  'edges':[edge for edge in context['edges'] if (edge['source'],edge['target']) in pairs],
                  'hops':hops,'min_hops':minimum,'llm_score':selected['score'],'reason':selected['reason'],
                  'edge_evidence':selected['edge_evidence'],'function_links':selected['function_links'],
                  'scope':scope,'oracle_only':True,'groundtruth':'single_modified_function_proxy_unverified_causality',
                  'source_review_dir':str(root.resolve())}
        (production if selected['production_path'] else teacher).append(exported)
    report(ordered,output)
    jsonl(output/'selected_production_auxiliary.jsonl',production)
    jsonl(output/'selected_teacher_test_or_unranked.jsonl',teacher)
    jsonl(output/'rejected_or_manual_cases.jsonl',rejected)
    verification={'verified_at_utc':datetime.now(timezone.utc).isoformat(),'status':'COMPLETE',
                  'issues':len(rows),'repositories':len({row['repo'].lower() for row in ordered}),
                  'candidate_reviews_verified':candidate_count,'candidate_verdicts':dict(verdicts),
                  'selected_paths_verified':len(production)+len(teacher),'production_auxiliary':len(production),
                  'teacher_test_or_unranked':len(teacher),'operational_errors':errors,'batches':provenance}
    dump(output/'verification.json',verification)
    bykey={(row['repo'].lower(),int(row['issue_number'])):row for row in ordered}
    lines=['# Case 3 manual checks after Gemini review','',
           'These are oracle-derived teacher decisions. Graph/source verification does not establish causal ground truth.','',
           '| Issue | Status | Selected hops | Score | LLM reason / review note |',
           '|---|---|---:|---:|---|']
    for repo,number,hypothesis in EXAMPLES:
        row=bykey.get((repo,number))
        if row is None:continue
        selected=row.get('selected') or {};reason=selected.get('reason') or hypothesis
        if row['status']=='no_accepted_path':
            reviews=load_lines(origins[row['instance_id']]/row['instance_id']/'reviews.jsonl')
            reason='; '.join(dict.fromkeys(review['reason'] for review in reviews))
        reason=reason.replace('|','/').replace('\n',' ')[:1200]
        packet=origins[row['instance_id']].parent/'manual'/f"{repo.replace('/','__')}-{number}.md"
        link=os.path.relpath(packet,output).replace('\\','/') if packet.is_file() else row['issue_url']
        lines.append(f"| [{repo} #{number}]({link}) | {row['status']} | {selected.get('hops','')} | {selected.get('score','')} | {reason} |")
    lines+=['','The production and test/unranked auxiliary exports are separate. Retrieval ranks and fix patches are not exported as student input features. Scores are uncalibrated teacher judgments; manually verify relevance and fix linkage before training.','']
    followup=output/'manual_followup'
    manual=[row for row in ordered if row['status']=='needs_manual_review']
    if manual:lines+=['## Cases requiring manual review','']
    for row in manual:
        iid=row['instance_id'];root=origins[iid];context=read(root/iid/'issue_context.json')
        nodes={node['id']:node for node in context['nodes']};target=nodes[row['target']]
        reviews=load_lines(root/iid/'reviews.jsonl')
        packet=[f"# {row['repo']} #{row['issue_number']}",'',f"Issue: {row['issue_url']}",'',
                '## Issue text','',context['issue'],'','## Target proxy at the base commit','',
                f"`{row['target']}` at `{row['base_commit']}`; target rank {row['target_rank']}; query tokens/cap {row.get('query_tokens')}/{row.get('model_max_tokens')}.",'',
                '```python',target['source'],'```','','## LLM observations','']
        seen=set()
        for review in reviews:
            key=(review['status'],review['reason'])
            if key not in seen:packet.append(f"- {review['status']} ({review['score']}): {review['reason']}");seen.add(key)
        packet+=['',f"PR for manual fix-link validation: {row['pr_url']}",'',
                 'Manual label: ______; reviewer: ______; causal/graph/retrieval evidence: ______.','']
        followup.mkdir(exist_ok=True)
        (followup/f'{iid}.md').write_text('\n'.join(packet),encoding='utf8')
        lines.append(f"- [{row['repo']} #{row['issue_number']}](manual_followup/{iid}.md)")
    (output/'MANUAL_CHECK_RESULTS.md').write_text('\n'.join(lines),encoding='utf8')
    print(json.dumps({key:value for key,value in verification.items() if key!='batches'},indent=2))
    return verification


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reviews',type=Path,nargs='+',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    for root in args.reviews:
        if args.output.resolve()==root.resolve():parser.error('Use a separate output directory to preserve original batches')
    summarize(args.reviews,args.output)


if __name__=='__main__':main()
