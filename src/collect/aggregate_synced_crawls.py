"""Deduplicate primary GitHub, local, Release-native and reviewed Case 3 issues."""
import argparse
import collections
import csv
from datetime import datetime,timezone
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'case3_recovery'))
from reverse_case3 import read,dump
from consolidate_progress import export,write_csv


def key(row):return str(row['repo_id']),int(row['issue_number'])


def aggregate(root):
    config=read(root/'progress_config.json');case3_progress=export(config)
    server=read(root/'server-audit/validated_server_native.json')
    if server['errors']:raise ValueError('Server native audit failed')
    local=read(root/'validated_native_additions.json')
    if local['errors']:raise ValueError('Local native audit failed')
    primary_meta={}
    for line in (root/'latest-master-report/unique_issues.jsonl').open(encoding='utf8'):
        record=json.loads(line);primary_meta[record['row']['instance_id']]=record['row']
    with (root/'latest-master-report/selected_issues.csv').open(encoding='utf-8-sig',newline='') as stream:primary=list(csv.DictReader(stream))
    for row in primary:row['pr_url']=primary_meta[row['instance_id']]['pr_url']
    native={};duplicates=[]
    for items,pool in [(primary,'github_primary'),(local['selected'],'local'),(server['selected'],'server_releases')]:
        for original in items:
            row=dict(original,source_pool=pool,scope='native_case1_case2',oracle_only=False)
            identity=key(row)
            if identity in native:
                if native[identity]['instance_id']!=row['instance_id']:raise ValueError('Conflicting native canonical instance')
                duplicates.append({'identity':identity,'pool':pool});continue
            for field in ['path','function_links']:
                value=row[field]
                if isinstance(value,str):
                    try:value=json.loads(value)
                    except json.JSONDecodeError:value=[value]
                row[field]=(' -> ' if field=='path' else ' | ').join(value)
            native[identity]=row
    with (root/'case3_llm_selected.csv').open(encoding='utf-8-sig',newline='') as stream:reviews=list(csv.DictReader(stream))
    server_ids={row['instance_id'] for row in read(root/'server-audit/all_issue_inventory.json')}
    local_ids={row['instance_id'] for row in local['selected']}
    native_case3=[];teachers=[];overlap=[]
    for review in reviews:
        if review['benchmark_excluded']=='True':continue
        if review['quality_status']!='passed':raise ValueError('Unsupported Case 3 selection')
        checkpoint=read(Path(review['source_review_dir'])/'issues'/f"{review['instance_id']}.json")
        issue=read(Path(checkpoint['source_dir'])/'issue.json')
        identity=key(issue)
        if identity in native:
            overlap.append({'instance_id':review['instance_id'],'already_counted_as':native[identity]['case']});continue
        pool='github_primary' if review['instance_id'] in primary_meta else 'server_releases' if review['instance_id'] in server_ids else 'local_or_historical'
        row=dict(review,repo_id=issue['repo_id'],case='case3_no_topk_path',hops=review['selected_hops'],
                 path=review['selected_path'],function_links=review['all_function_links'],source_pool=pool,oracle_only=True,
                 scope='case3_production_auxiliary' if review['training_eligible']=='True' else 'case3_teacher_only')
        (native_case3 if review['training_eligible']=='True' else teachers).append(row)
    qualified=list(native.values())+native_case3
    if len({key(row) for row in qualified})!=len(qualified):raise ValueError('Duplicate qualified issue')
    fields=['repo','repo_id','issue_number','issue_url','pr_url','instance_id','case','scope','source_pool','hops','path','function_links','oracle_only','embedding_device']
    write_csv(root/'all_qualified_issues.csv',fields,qualified)
    write_csv(root/'all_qualified_including_teacher.csv',fields,qualified+teachers)
    raw=read(root/'server-audit/audit_summary.json');primary_summary=read(root/'latest-master-report/summary.json');local_summary=read(root/'local-report/summary.json')
    if raw['status']!='COMPLETE' or local_summary['status']!='COMPLETE':raise ValueError('Raw cohort audit is incomplete')
    counts=collections.Counter(row['case'] for row in native.values())
    summary={'updated_at_utc':datetime.now(timezone.utc).isoformat(),'status':'COMPLETE',
             'release_batches_restored':raw['batch_count'],'server_repositories':raw['repositories'],
             'native_case1':counts['case1_direct'],'native_case2':counts['case2_forward'],'native_selected':len(native),
             'github_primary_native':len(primary),'local_native':len(local['selected']),'server_release_native':len(server['selected']),
             'case3_known':case3_progress['known_unique_case3'],'case3_llm_selected':case3_progress['selected_current'],
             'case3_production_after_exclusions':len(native_case3),'case3_teacher_only_after_exclusions':len(teachers),
             'case3_selected_hops':case3_progress['selected_hops'],
             'qualified_unique_production':len(qualified),'qualified_unique_including_teacher':len(qualified)+len(teachers),
             'source_pool_counts':dict(collections.Counter(row['source_pool'] for row in qualified)),
             'primary_raw_unique':primary_summary['raw_unique'],'primary_evaluated':primary_summary['evaluated_unique'],
             'local_raw_unique':local_summary['unique_raw_issues'],'local_evaluated':local_summary['unique_evaluated_issues'],
             'server_raw_unique':raw['raw_unique_issues'],'server_evaluated':raw['evaluated_unique'],
             'duplicate_native_copies':duplicates,'case3_already_counted_as_native':overlap,
             'verification_errors':case3_progress['verification_errors'],
             'scope':'Frozen 29 GitHub Release batches through 2026-12-22 plus latest primary report and completed local crawl. Unreviewed Case 3 issues are not counted as qualified. CPU/CUDA provenance is retained.'}
    dump(root/'crawl_totals.json',summary);dump(root/'qualified_records.json',qualified)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',type=Path,required=True)
    args=parser.parse_args();print(json.dumps(aggregate(args.root),ensure_ascii=False,indent=2))
