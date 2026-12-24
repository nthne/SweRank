#!/usr/bin/env python3
"""Resume new/error cases and recheck legacy positive paths under issue relevance policy."""
import argparse
import copy
import csv
from datetime import datetime,timezone
from pathlib import Path
import sqlite3
import threading

from consolidate_progress import export,verify_selected
from reverse_case3 import (REVIEW_POLICY,configure,read,dump,process,report,
                           source_reader,final_packet,final_review,abstention_status)


def recheck(record,args,db):
    origin=Path(record['prior_review_dir'])
    previous=read(origin/'issues'/f"{record['instance_id']}.json")
    verify_selected(previous,origin)
    row=copy.deepcopy(previous);selected=row['selected']
    directory=Path(record['source_dir']);issue=read(directory/'issue.json');graph=read(directory/'graph.json')
    if issue['instance_id']!=row['instance_id'] or issue['base_commit']!=row['base_commit'] or issue['target']!=row['target']:
        raise ValueError('Recheck raw issue identity mismatch')
    get,archive=source_reader(directory,issue,{node['id']:node for node in graph['nodes']})
    try:
        packet=final_packet(issue['query'],row['target'],[selected],get)
        pairs=set(zip(selected['nodes'],selected['nodes'][1:]))
        context={'issue':issue['query'],'target_proxy':row['target'],'nodes':packet['nodes'],
                 'edges':[edge for edge in graph['edges'] if (edge['source'],edge['target']) in pairs]}
        dump(args.output/row['instance_id']/'issue_context.json',context)
        assessment=final_review(packet,args,db)
    finally:
        if archive:archive.close()
    row.update(review_policy=REVIEW_POLICY,review_scope='selected_path_recheck',
               prior_review_dir=str(origin),prior_selected=copy.deepcopy(selected),quality_assessment=assessment,
               quality_reason=assessment['reason'])
    if assessment['selected_id'] is None:
        row['selected']=None
        row['status']=abstention_status([assessment])
    else:
        selected.update(description_sufficient='yes',issue_relevance='yes',quality_reason=assessment['reason'])
    return row


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--limit',type=int,default=0)
    args=parser.parse_args();config=read(args.config)
    args.provider='cloudflare';args.model=None;args.base_url=None;args.prepare_only=False
    args.min_hops=1;args.max_paths=0;args.batch=2;args.max_chars=500000;args.stop_event=threading.Event()
    configure(args);args.output.mkdir(parents=True,exist_ok=True)
    with args.manifest.open(encoding='utf-8-sig',newline='') as stream:jobs=list(csv.DictReader(stream))
    if len({job['instance_id'] for job in jobs})!=len(jobs):raise ValueError('Duplicate queue issue')
    db=sqlite3.connect(args.output/'llm_cache.sqlite',timeout=60)
    db.execute('pragma journal_mode=WAL');db.execute('create table if not exists cache(id text primary key,response text)');db.commit()
    count=0;active=None
    def receipt(status,error=None):
        rows=[read(path) for path in (args.output/'issues').glob('*.json')]
        report(rows,args.output)
        dump(args.output/'run_progress.json',{'updated_at_utc':datetime.now(timezone.utc).isoformat(),
             'status':status,'expected_issues':len(jobs),'completed_checkpoints':len(rows),
             'review_policy':REVIEW_POLICY,'active_instance_id':active,'error':error,
             'workers':1,'min_hops':1})
        export(config)
    try:
        for record in jobs:
            active=record['instance_id'];checkpoint=args.output/'issues'/f'{active}.json'
            if checkpoint.exists():
                old=read(checkpoint)
                if old.get('review_policy')==REVIEW_POLICY and old['status'] not in {'processing_error','incomplete_review'}:continue
            receipt('RUNNING')
            try:
                if record['mode']=='recheck_selected':row=recheck(record,args,db)
                elif record['mode']=='full_review':row=process(Path(record['source_dir']),args,db)
                else:raise ValueError('Invalid queue mode')
            except Exception as error:
                row=dict(record,status='processing_error',selected=None,error=type(error).__name__+': '+str(error))
            dump(checkpoint,row);count+=1;receipt('RUNNING')
            print(active,row['status'],flush=True)
            if args.limit and count>=args.limit:break
        active=None
        completed=[read(args.output/'issues'/f"{job['instance_id']}.json") for job in jobs if (args.output/'issues'/f"{job['instance_id']}.json").is_file()]
        status='COMPLETE' if len(completed)==len(jobs) and all(row['status'] not in {'processing_error','incomplete_review'} for row in completed) else 'NEEDS_ATTENTION'
        receipt(status)
    except (SystemExit,KeyboardInterrupt) as error:
        receipt('PAUSED',str(error));raise
    finally:db.close()


if __name__=='__main__':main()
