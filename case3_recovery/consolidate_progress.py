#!/usr/bin/env python3
"""Export deduplicated live Case 3 progress without treating old policy as training-ready."""
import argparse
import ast
import collections
import csv
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import quote

from reverse_case3 import REVIEW_POLICY,read,dump


def load_state(config):
    rows={};origins={}
    for layer in config['layers']:
        root=Path(layer)
        for checkpoint in sorted((root/'issues').glob('*.json')):
            row=read(checkpoint);iid=row['instance_id']
            previous=rows.get(iid,{})
            if row.get('selected') is None and previous.get('selected') and row.get('status') not in {'prepared','no_incoming_path'}:
                row.setdefault('prior_selected',previous['selected'])
            rows[iid]=dict(previous,**row)
            origins[iid]=root
    identities={}
    for iid,row in rows.items():
        if row.get('repo') and row.get('issue_number'):
            key=(row['repo'].lower(),int(row['issue_number']))
            if key in identities and identities[key]!=iid:raise ValueError('Conflicting instance IDs for '+str(key))
            identities[key]=iid
    return rows,origins


def write_csv(path,fields,rows):
    # Preserve manual edits, including when Excel briefly locks the export.
    temporary=path.with_suffix('.tmp')
    with temporary.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
        writer.writeheader();writer.writerows(rows)
    try:temporary.replace(path)
    except PermissionError:temporary.replace(path.with_name(path.stem+'_latest.csv'))


def verify_selected(row,root):
    selected=row['selected'];path=selected['nodes'];hops=len(path)-1
    context=read(root/row['instance_id']/'issue_context.json')
    nodes={node['id']:node for node in context['nodes']}
    edges={(edge['source'],edge['target']) for edge in context['edges']}
    assert 1<=hops<=5 and hops==selected['hops'] and len(set(path))==len(path)
    assert path[-1]==row['target'] and selected['score']>=80 and selected['target_supported']=='yes'
    assert len(selected['edge_evidence'])==hops and all((u,v) in edges for u,v in zip(path,path[1:]))
    if row.get('review_policy')==REVIEW_POLICY:
        assert selected.get('description_sufficient')=='yes' and selected.get('issue_relevance')=='yes'
        assessment=row.get('quality_assessment') or row['final_relevance_assessments'][-1]
        assert assessment['selected_id']==selected['id']
        assert assessment['description_sufficient']=='yes' and assessment['issue_relevance']=='yes'
    links=[];functions=0
    for node_id in path:
        node=nodes[node_id]
        assert node['source_quality'] in {'verified_base_snapshot','verified_base_commit_blob'}
        source=node['source']
        # A class method may contain column-zero lines inside a multiline string.
        # Keep its original indentation when parsing under a synthetic suite.
        try:tree=ast.parse(source)
        except IndentationError:tree=ast.parse('if True:\n'+source)
        expected=node_id.rsplit('/',1)[-1]
        assert any(isinstance(item,(ast.FunctionDef,ast.AsyncFunctionDef)) and item.name==expected for item in ast.walk(tree))
        functions+=1
        links.append(f"https://github.com/{row['repo']}/blob/{row['base_commit']}/{quote(node['path'])}#L{node['start_line']}-L{node['end_line']}")
    assert links==selected['function_links']
    return functions


def export(config):
    output=Path(config['output']);output.mkdir(parents=True,exist_ok=True)
    rows,origins=load_state(config)
    excluded={repo.lower() for repo in read(Path(config['exclusions']))['excluded_repos']}
    csv_path=output/'case3_llm_selected_manual_check.csv';manual={}
    manual_sources=[csv_path,output/'case3_llm_selected_manual_check_latest.csv',output/'case3_llm_review_history.csv']
    for source in sorted((path for path in manual_sources if path.is_file()),key=lambda path:path.stat().st_mtime_ns):
        with source.open(encoding='utf-8-sig',newline='') as stream:
            for row in csv.DictReader(stream):
                manual.setdefault(row['instance_id'],{}).update({key:row[key] for key in ('manual_verdict','manual_notes') if row.get(key)})
    exports=[];progress=[];errors=[];functions=0
    selected_hops=collections.Counter();passed_hops=collections.Counter();production=teacher=benchmarks=0
    for iid,row in sorted(rows.items(),key=lambda pair:(pair[1].get('repo','').lower(),int(pair[1].get('issue_number') or 0))):
        selected=row.get('selected');historical=selected or row.get('prior_selected')
        policy_current=row.get('review_policy')==REVIEW_POLICY
        quality_status=('passed' if selected else 'rejected') if policy_current else ('pending_recheck' if selected else 'not_selected')
        if row['status'] in {'processing_error','incomplete_review'}:quality_status='operational_error'
        benchmark=row.get('repo','').lower() in excluded
        verified=False
        if selected:
            try:functions+=verify_selected(row,origins[iid]);verified=True
            except (AssertionError,KeyError,ValueError,SyntaxError,OSError) as error:
                errors.append({'instance_id':iid,'error':type(error).__name__+': '+str(error)});quality_status='verification_failed'
            selected_hops[str(selected['hops'])]+=1
            if selected['production_path']:production+=1
            else:teacher+=1
            benchmarks+=int(benchmark)
        eligible=bool(selected and verified and policy_current and not benchmark and selected['production_path'])
        passed=bool(selected and verified and policy_current)
        if passed:passed_hops[str(selected['hops'])]+=1
        assessments=row.get('final_relevance_assessments',[])
        quality_reason=row.get('quality_reason') or (assessments[-1]['reason'] if assessments else '')
        common=dict(row,benchmark_excluded=benchmark,review_policy=row.get('review_policy','legacy'),
                    quality_status=quality_status,training_eligible=eligible,source_review_dir=str(origins[iid]),
                    current_selected=bool(selected),quality_reason=quality_reason)
        progress.append(common)
        if not historical:continue
        links=historical['function_links'];path=historical['nodes']
        flat=dict(common,stt=len(exports)+1,production_path=historical['production_path'],
                  selected_hops=historical['hops'],selected_score=historical['score'],selected_entry_rank=historical.get('entry_rank'),
                  selected_path=' -> '.join(path),selected_reason=historical['reason'],
                  selected_edge_evidence=' | '.join(historical['edge_evidence']),
                  target_func_link=links[-1],all_function_links=' | '.join(links),
                  manual_verdict='',manual_notes='')
        for index,(node,link) in enumerate(zip(path,links)):
            flat[f'node_{index}_name']=node;flat[f'node_{index}_link']=link
        flat.update(manual.get(iid,{}));exports.append(flat)
    fields=['stt','instance_id','repo','issue_number','issue_url','pr_url','base_commit','target','target_rank',
            'status','current_selected','review_policy','quality_status','quality_reason','benchmark_excluded',
            'training_eligible','production_path','selected_hops','selected_score','selected_entry_rank',
            'selected_path','selected_reason','selected_edge_evidence','target_func_link','all_function_links']
    fields+=[field for index in range(6) for field in (f'node_{index}_name',f'node_{index}_link')]
    fields+=['source_review_dir','query_tokens','model_max_tokens','manual_verdict','manual_notes']
    write_csv(csv_path,fields,exports)
    write_csv(output/'case3_llm_review_history.csv',fields,exports)
    write_csv(output/'case3_llm_selected.csv',fields,[row for row in exports if row['current_selected']])
    write_csv(output/'case3_training_ready.csv',fields,[row for row in exports if row['training_eligible']])
    write_csv(output/'case3_all_progress.csv',['instance_id','repo','issue_number','issue_url','pr_url','status',
              'current_selected','review_policy','quality_status','quality_reason','benchmark_excluded','training_eligible','source_review_dir'],progress)
    summary={'updated_at_utc':datetime.now(timezone.utc).isoformat(),'known_unique_case3':len(rows),
             'known_repositories':len({row.get('repo') for row in rows.values()}),
             'statuses':dict(collections.Counter(row['status'] for row in rows.values())),
             'selected_current':sum(bool(row.get('selected')) for row in rows.values()),'selected_production':production,
             'selected_teacher':teacher,'selected_benchmark_overlap':benchmarks,'selected_hops':dict(selected_hops),
             'issue_relevance_passed':sum(passed_hops.values()),'issue_relevance_passed_hops':dict(passed_hops),
             'quality_statuses':dict(collections.Counter(row['quality_status'] for row in progress)),
             'training_ready_production':sum(row['training_eligible'] for row in exports),
             'selected_function_occurrences_verified':functions,'verification_errors':errors,
             'scope':'Frozen branch/local/server inventory; live crawlers can add further issues. Legacy positive paths are held until issue relevance is rechecked.'}
    dump(output/'progress_summary.json',summary)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',type=Path,required=True)
    args=parser.parse_args();print(export(read(args.config)))
