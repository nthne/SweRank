#!/usr/bin/env python3
"""Combine audited native selections and current Case 3 exports by stable issue identity."""
import argparse
import collections
import csv
from datetime import datetime,timezone
import json
from pathlib import Path

from consolidate_progress import export,write_csv
from reverse_case3 import read,dump


def summarize(root):
    config=read(root/'progress_config.json');case3_summary=export(config)
    report_root=root/'latest-master-report'
    meta=read(report_root/'summary.json')
    if meta['integrity_errors'] or meta['benchmark_overlap']:raise ValueError('Native master report has integrity errors')
    with (report_root/'selected_issues.csv').open(encoding='utf-8-sig',newline='') as stream:remote=list(csv.DictReader(stream))
    with (report_root/'unique_issues.jsonl').open(encoding='utf8') as stream:
        remote_meta={row['row']['instance_id']:row['row'] for row in map(json.loads,stream)}
    for row in remote:row['pr_url']=remote_meta[row['instance_id']]['pr_url']
    additions=read(root/'validated_native_additions.json')
    if additions['errors']:raise ValueError('Native local validation failed')
    native={};native_ids=set()
    for rows,source in ((remote,'github_master'),(additions['selected'],'local_crawl')):
        for record in rows:
            row=dict(record);key=(row['repo'].lower(),int(row['issue_number']))
            if key in native:raise ValueError('Duplicate qualified native issue: '+str(key))
            identity=(str(row['repo_id']),int(row['issue_number']))
            if identity in native_ids:raise ValueError('Duplicate stable native issue identity')
            native_ids.add(identity)
            links=row['function_links'];path=row['path']
            native[key]=dict(row,scope='native_case1_case2',source_pool=source,
                             function_links=links if isinstance(links,str) else ' | '.join(links),
                             path=path if isinstance(path,str) else ' -> '.join(path))
    with (root/'case3_llm_selected.csv').open(encoding='utf-8-sig',newline='') as stream:case3=list(csv.DictReader(stream))
    accepted=[];teacher=[]
    for record in case3:
        if record['benchmark_excluded']=='True':continue
        if record['quality_status']!='passed':raise ValueError('Unreviewed Case 3 cannot be added')
        key=(record['repo'].lower(),int(record['issue_number']))
        if key in native:raise ValueError('Case 3 overlaps native selected issue: '+str(key))
        checkpoint=read(Path(record['source_review_dir'])/'issues'/f"{record['instance_id']}.json")
        issue=read(Path(checkpoint['source_dir'])/'issue.json')
        if (str(issue['repo_id']),int(issue['issue_number'])) in native_ids:raise ValueError('Case 3 overlaps stable native identity')
        row=dict(record,case='case3_no_topk_path',scope='case3_production_auxiliary' if record['production_path']=='True' else 'case3_teacher_test_or_unranked',
                 hops=record['selected_hops'],path=record['selected_path'],function_links=record['all_function_links'])
        (accepted if record['training_eligible']=='True' else teacher).append(row)
    fields=['repo','issue_number','issue_url','pr_url','instance_id','case','scope','hops','path','function_links','source_pool']
    write_csv(root/'all_qualified_issues.csv',fields,list(native.values())+accepted)
    write_csv(root/'all_qualified_including_teacher.csv',fields,list(native.values())+accepted+teacher)
    counts=collections.Counter(row['case'] for row in native.values())
    summary={'updated_at_utc':datetime.now(timezone.utc).isoformat(),
             'native_case1':counts['case1_direct'],'native_case2':counts['case2_forward'],
             'native_selected':len(native),'github_master_selected':len(remote),'local_native_additions_validated':len(additions['selected']),
             'case3_known':case3_summary['known_unique_case3'],'case3_llm_selected':len(case3),
             'case3_selected_hops':case3_summary['selected_hops'],
             'case3_selected_benchmark_excluded':case3_summary['selected_benchmark_overlap'],
             'case3_training_ready_production':len(accepted),'case3_teacher_only_nonbenchmark':len(teacher),
             'qualified_unique_issues_with_case3_production':len(native)+len(accepted),
             'qualified_unique_issues_including_teacher':len(native)+len(accepted)+len(teacher),
             'identity_overlap':0,'verification_errors':case3_summary['verification_errors'],
             'native_evaluated_cutoff':additions.get('native_evaluated_cutoff'),
             'scope':'Latest downloaded GitHub master report + frozen live-local snapshot + recovered Case 3 server records. Does not claim unseen server artifacts. Case 3 remains oracle auxiliary; teacher-only paths are not production training.'}
    dump(root/'crawl_totals.json',summary)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',type=Path,required=True)
    args=parser.parse_args();print(json.dumps(summarize(args.root),ensure_ascii=False,indent=2))
