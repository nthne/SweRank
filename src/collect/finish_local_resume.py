"""Supervise a resumed local crawl, rebuild reports, and review newly recovered Case 3."""
import argparse
import ast
import csv
import ctypes
from ctypes import wintypes
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile

from local_env import load_local_env
from navigation_resume import read,write

ROOT=Path(__file__).resolve().parents[2]


def wait_process(pid):
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.WaitForSingleObject.restype=wintypes.DWORD
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenProcess(0x00100000,False,pid)
    if not handle:
        if ctypes.get_last_error()==87:return
        raise RuntimeError('Cannot wait for crawl process')
    try:
        while kernel.WaitForSingleObject(handle,1000)==258:pass
    finally:kernel.CloseHandle(handle)


def classify_empty(directory):
    """Bind terminal source failures to a checked archive and retained evidence."""
    from et1_single_root_paths import is_source
    row=read(directory/'issue.json');graph=read(directory/'graph.json');snap=read(directory/'snapshot.json')
    if any(is_source(node['path']) for node in graph['nodes']):return None
    archive=directory.parent.parent/'snapshots'/snap['file']
    with archive.open('rb') as stream:checksum=hashlib.file_digest(stream,'sha256').hexdigest()
    if checksum!=snap['sha256'] or snap['commit']!=row['base_commit']:raise ValueError('Empty corpus snapshot identity mismatch')
    source_path=row['target'].partition('.py/')[0]+'.py'
    with tarfile.open(archive) as snapshot:
        with snapshot.extractfile(source_path) as stream:source=stream.read().decode('utf8')
    try:ast.parse(source)
    except SyntaxError as error:
        receipt={'reason':'target_not_parseable_by_frozen_runtime','instance_id':row['instance_id'],
                 'repo':row['repo'],'issue_number':row['issue_number'],'base_commit':row['base_commit'],
                 'snapshot_sha256':checksum,'python':sys.version.split()[0],
                 'parse_error':error.msg,'line':error.lineno,'training_eligible':False}
        write(directory/'ineligible.json',receipt)
        return receipt
    if (directory/'ineligible.json').exists():
        saved=read(directory/'ineligible.json')
        if (saved.get('reason')=='source_materialization_unavailable' and saved.get('instance_id')==row['instance_id']
                and saved.get('base_commit')==row['base_commit'] and saved.get('snapshot_sha256')==checksum
                and saved.get('training_eligible') is False):return saved
    return None


def failures(raw):
    from navigation_quarantine import validate_quarantine
    retry=[];ineligible=[]
    for pattern in ('repos/*/repo_error.json','repos/*/api_deferred.json','repos/*/issues/*/error.json'):
        for path in raw.glob(pattern):
            error=read(path)
            if path.parent.parent.name=='issues' and validate_quarantine(path.parent)[0]:continue
            if error.get('error')=='empty_corpus':
                terminal=classify_empty(path.parent)
                if terminal:ineligible.append(terminal);continue
            retry.append(str(path))
    return retry,ineligible


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wait-pid',type=int,default=0,help='0 resumes directly from saved errors')
    parser.add_argument('--run-dir',type=Path,required=True)
    parser.add_argument('--raw',type=Path,required=True)
    parser.add_argument('--aggregate-root',type=Path,required=True)
    args=parser.parse_args();load_local_env();args.run_dir.mkdir(parents=True,exist_ok=True)
    state={'started_at_utc':datetime.now(timezone.utc).isoformat(),'status':'RUNNING','stage':'waiting_for_crawl','crawler_pid':args.wait_pid}
    def save(stage,**extra):
        state.update(stage=stage,updated_at_utc=datetime.now(timezone.utc).isoformat(),**extra)
        write(args.run_dir/'pipeline_status.json',state)
    def run(stage,command):
        save(stage)
        with (args.run_dir/(stage+'.log')).open('a',encoding='utf8') as log:
            child=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT)
            save(stage,stage_pid=child.pid)
            code=child.wait()
        save(stage,stage_pid=None,last_exit_code=code)
        if code:raise RuntimeError(stage+' failed; inspect '+stage+'.log')
    save('waiting_for_crawl')
    try:
        if args.wait_pid:wait_process(args.wait_pid)
        config=read(args.raw/'config.json')
        keys=['repos_file','exclusions','model_revision','max_issues_per_repo','max_prs','pr_pages','min_stars',
              'max_size_kb','max_functions','raw_depth','path_safety_limit','embedding_max_tokens','shard_index','shard_count']
        command=[sys.executable,str(ROOT/'src/collect/master_navigation_v2.py'),'--output',str(args.raw),'--retry-errors-only']
        for key in keys:command+=['--'+key.replace('_','-'),str(config[key])]
        for attempt in range(2):
            retry,ineligible=failures(args.raw)
            if not retry:break
            run('crawl_retry_'+str(attempt+2),command)
        retry,ineligible=failures(args.raw)
        save('rebuilding_selection',remaining_retryable_errors=retry,ineligible_cases=ineligible)
        selected=args.run_dir/'selected';report=args.run_dir/'report'
        run('select',[sys.executable,str(ROOT/'src/collect/select_navigation_dataset.py'),'--raw',str(args.raw.parent),'--selected',str(selected)])
        run('report',[sys.executable,str(ROOT/'src/collect/crawl_navigation.py'),'report','--raw',str(args.raw.parent),'--selected',str(selected),'--output',str(report),'--expected-shards','1'])
        # select() validates paths, complete enumeration and source checksums.
        master=args.aggregate_root/'latest-master-report'
        remote={}
        with (master/'unique_issues.jsonl').open(encoding='utf8') as stream:
            for record in map(json.loads,stream):remote[(str(record['row']['repo_id']),int(record['row']['issue_number']))]=record
        additions=[]
        with (selected/'selected_issues.csv').open(encoding='utf-8-sig',newline='') as stream:
            for record in csv.DictReader(stream):
                if (str(record['repo_id']),int(record['issue_number'])) in remote:continue
                directory=args.raw.parent/record['artifact_path'];issue=read(directory/'issue.json')
                additions.append(dict(record,pr_url=issue['pr_url'],source_dir=str(directory.resolve()),
                                      path=json.loads(record['path']),function_links=json.loads(record['function_links'])))
        native_paths=list(args.raw.glob('repos/*/issues/*/result.json'))
        native=[read(path) for path in native_paths]
        write(args.aggregate_root/'validated_native_additions.json',{'selected':additions,'errors':[],
              'native_evaluated_cutoff':len(native),'selection_dir':str(selected.resolve())})
        sys.path.insert(0,str(ROOT/'case3_recovery'))
        from consolidate_progress import load_state
        progress_config=args.aggregate_root/'progress_config.json';progress=read(progress_config);known,_=load_state(progress)
        records=[]
        for path,result in zip(native_paths,native):
            if result['case']!='case3_no_topk_path' or result['instance_id'] in known:continue
            directory=path.parent
            issue=read(directory/'issue.json')
            records.append(dict(issue,target_rank=result['target_rank'],source_dir=str(directory.resolve()),mode='full_review',prior_review_dir=''))
        save('case3_inventory',new_case3=len(records),native_selected=len(additions))
        if records:
            case3=args.run_dir/'case3';case3.mkdir(exist_ok=True);manifest=case3/'queue.csv'
            fields=['instance_id','repo','issue_number','issue_url','pr_url','base_commit','target','target_rank','source_dir','mode','prior_review_dir']
            with manifest.open('w',encoding='utf-8-sig',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(records)
            run('case3_prepare',[sys.executable,str(ROOT/'case3_recovery/reverse_case3.py'),'--manifest',str(manifest),'--input',str(args.raw.parent),'--output',str(case3/'prepared'),'--prepare-only','--min-hops','1'])
            progress['layers'] += [str(case3/'prepared'),str(case3/'review')]
            write(progress_config,progress)
            run('case3_review',[sys.executable,str(ROOT/'case3_recovery/continue_review.py'),'--config',str(progress_config),'--manifest',str(manifest),'--output',str(case3/'review')])
            if read(case3/'review/run_progress.json')['status']!='COMPLETE':raise RuntimeError('New Case 3 review needs attention')
        run('aggregate',[sys.executable,str(ROOT/'case3_recovery/summarize_crawl.py'),'--root',str(args.aggregate_root)])
        totals=read(args.aggregate_root/'crawl_totals.json')
        save('finished',status='NEEDS_ATTENTION' if retry else 'COMPLETE_WITH_INELIGIBLE' if ineligible else 'COMPLETE',
             totals=totals,report_dir=str(report.resolve()),selected_dir=str(selected.resolve()))
    except Exception as error:
        save(state['stage'],status='NEEDS_ATTENTION',error=type(error).__name__+': '+str(error))
        raise


if __name__=='__main__':main()
