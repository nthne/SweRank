#!/usr/bin/env python3
"""Wait for an existing review run, retry failed issues, and rebuild full reports."""
import argparse
import csv
import ctypes
from ctypes import wintypes
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from reverse_case3 import read,dump,report,REVIEW_POLICY


def wait_for_windows_process(pid):
    if os.name!='nt':raise RuntimeError('--wait-pid currently supports Windows only')
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.WaitForSingleObject.restype=wintypes.DWORD
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenProcess(0x00100000,False,pid)
    if not handle:raise RuntimeError('Cannot open the requested review process for waiting')
    try:
        while True:
            status=kernel.WaitForSingleObject(handle,1000)
            if status==0:break
            if status!=258:raise RuntimeError('Waiting for the review process failed')
    finally:kernel.CloseHandle(handle)


def collect(expected,output):
    rows={}
    for record in expected:
        path=output/'issues'/f"{record['instance_id']}.json"
        if path.is_file():rows[record['instance_id']]=read(path)
    return rows


def needs_retry(record,row,min_hops=1):
    if row is None or row.get('status') in {'processing_error','incomplete_review'}:return True
    if row.get('status')=='no_incoming_path':return False
    # A different hop policy changes candidate coverage and permitted pruning.
    return int(row.get('min_hops',2))!=min_hops or row.get('review_policy')!=REVIEW_POLICY


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--wait-pid',type=int)
    parser.add_argument('--workers',type=int,default=8)
    parser.add_argument('--min-hops',type=int,choices=[1,2],default=1)
    args=parser.parse_args()
    with args.manifest.open(encoding='utf-8-sig',newline='') as stream:
        reader=csv.DictReader(stream);fields=reader.fieldnames;expected=list(reader)
    if args.wait_pid:
        print('Waiting for the initial review process to finish',flush=True)
        wait_for_windows_process(args.wait_pid)
    retries=[]
    for round_index,(batch,max_chars) in enumerate([(4,100000),(2,500000)],1):
        rows=collect(expected,args.output)
        pending=[record for record in expected if needs_retry(record,rows.get(record['instance_id']),args.min_hops)]
        if not pending:break
        manifest=args.output/f'retry-{round_index}-manifest.csv'
        with manifest.open('w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(pending)
        command=[sys.executable,str(Path(__file__).with_name('reverse_case3.py')),
                 '--manifest',str(manifest),'--input',str(args.input),'--output',str(args.output),
                 '--workers',str(args.workers),'--batch',str(batch),'--max-chars',str(max_chars),'--min-hops',str(args.min_hops)]
        print(f'Retry round {round_index}: {len(pending)} issues',flush=True)
        with (args.output/f'retry-{round_index}.log').open('w',encoding='utf8') as log:
            completed=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,check=False)
        retries.append({'round':round_index,'issues':len(pending),'batch':batch,'max_chars':max_chars,'exit_code':completed.returncode})
        if completed.returncode:break
    records=collect(expected,args.output)
    missing=[r['instance_id'] for r in expected if r['instance_id'] not in records]
    rows=[records[r['instance_id']] for r in expected if r['instance_id'] in records]
    report(rows,args.output)
    failures=[{k:r.get(k) for k in ['instance_id','repo','status','error','review_errors']}
              for r in rows if needs_retry({},r,args.min_hops)]
    # Independently verify the final selected path against the frozen prepared graph.
    prepared=args.output.parent/'prepared';verified=0
    for row in rows:
        selected=row.get('selected')
        if not selected:continue
        context=read(prepared/row['instance_id']/'issue_context.json')
        edges={(edge['source'],edge['target']) for edge in context['edges']}
        nodes={node['id']:node for node in context['nodes']};path=selected['nodes']
        minimum=int(row.get('min_hops',2))
        if (not minimum<=len(path)-1<=5 or selected['hops']!=len(path)-1 or path[-1]!=row['target']
                or len(set(path))!=len(path) or any((u,v) not in edges for u,v in zip(path,path[1:]))
                or any(nodes[node]['source_quality'] not in {'verified_base_snapshot','verified_base_commit_blob'} for node in path)):
            raise RuntimeError('Final path verification failed for '+row['instance_id'])
        verified+=1
    receipt={'finished_at_utc':datetime.now(timezone.utc).isoformat(),'expected_issues':len(expected),
             'reported_issues':len(rows),'missing_issues':missing,'operational_errors':failures,
             'retry_rounds':retries,'selected_paths_verified':verified,
             'min_hops':args.min_hops,
             'review_policy':REVIEW_POLICY,
             'status':'COMPLETE' if not missing and not failures else 'NEEDS_ATTENTION'}
    dump(args.output/'run_finished.json',receipt)
    print(json.dumps(receipt),flush=True)
    print(json.dumps(read(args.output/'summary.json')),flush=True)
    if missing or failures:raise SystemExit(1)


if __name__=='__main__':main()
