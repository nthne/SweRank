#!/usr/bin/env python3
"""Fetch full files needed by reverse paths at immutable base commits via GitHub.

Checks Git blob SHA1 plus local SHA256; never executes repository code. Only a
GitHub token is used here. No LLM calls or Google credentials are required.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request
from urllib.parse import quote
from reverse_case3 import read, dump, paths


def fetch_file(job, token):
    destination, repo, commit, path=job
    meta_path=destination.with_suffix(destination.suffix+'.meta.json')
    if destination.is_file() and meta_path.is_file():
        meta=read(meta_path);data=destination.read_bytes()
        if (meta.get('sha256')==hashlib.sha256(data).hexdigest() and meta.get('commit')==commit
                and meta.get('repo')==repo and meta.get('path')==path
                and meta.get('blob_sha')==hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()):return 'cached'
    url=f'https://api.github.com/repos/{repo}/contents/{quote(path,safe="/")}?ref={commit}'
    request=urllib.request.Request(url,headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','User-Agent':'SweRank-case3-source'})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request,timeout=90) as response: record=json.load(response)
            break
        except urllib.error.HTTPError as error:
            status=error.code;error.close()
            if status not in (429,500,502,503,504) or attempt==4:raise RuntimeError(f'GitHub source HTTP {status} for {repo}@{commit}:{path}') from None
            time.sleep(2**attempt)
        except (urllib.error.URLError,TimeoutError):
            if attempt==4:raise RuntimeError(f'GitHub source connection failed for {repo}:{path}') from None
            time.sleep(2**attempt)
    if record.get('encoding')!='base64' or record.get('type')!='file':raise ValueError('Expected base64 source file')
    data=base64.b64decode(record['content']);blob=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
    if blob!=record['sha']:raise ValueError('Git blob hash mismatch')
    destination.parent.mkdir(parents=True,exist_ok=True)
    temp=destination.with_suffix(destination.suffix+'.partial');temp.write_bytes(data);temp.replace(destination)
    dump(meta_path,{'repo':repo,'commit':commit,'path':path,'blob_sha':blob,'sha256':hashlib.sha256(data).hexdigest(),'source_url':url})
    return 'downloaded'


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--inventory',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=6);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();token=os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if not token:parser.error('Set GH_TOKEN or GITHUB_TOKEN in the process environment')
    if not 1<=args.workers<=8:parser.error('--workers must be 1..8')
    jobs=set()
    for row in read(args.inventory):
        if not row.get('source_dir'):continue
        directory=Path(row['source_dir']);issue=read(directory/'issue.json');graph=read(directory/'graph.json')
        nodes={n['id']:n for n in graph['nodes']};incoming={}
        for edge in graph['edges']:incoming.setdefault(edge['target'],set()).add(edge['source'])
        required={issue['target']}
        for candidate in paths(issue['target'],incoming,5):required.update(candidate)
        for node in required:
            path=nodes[node]['path'];destination=directory.parent.parent/'base_sources'/issue['base_commit']/path
            if (directory.parent.parent/'base_sources').resolve() not in destination.resolve().parents:raise ValueError('Unsafe source path')
            jobs.add((destination,issue['repo'],issue['base_commit'],path))
    log=[]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures={pool.submit(fetch_file,job,token):job for job in sorted(jobs)}
        for future in as_completed(futures):
            job=futures[future]
            try:row={'repo':job[1],'commit':job[2],'path':job[3],'status':future.result()}
            except Exception as error:row={'repo':job[1],'commit':job[2],'path':job[3],'status':'error','error':str(error)}
            log.append(row);dump(args.output/'source_download_log.json',log)
            if len(log)%25==0:print(f'Source files {len(log)}/{len(jobs)}',flush=True)
    errors=sum(r['status']=='error' for r in log)
    dump(args.output/'source_download_summary.json',{'files':len(jobs),'errors':errors})
    print(json.dumps({'files':len(jobs),'errors':errors}),flush=True)
    if errors:raise SystemExit('Some source files unavailable; see source_download_log.json')


if __name__=='__main__':main()
