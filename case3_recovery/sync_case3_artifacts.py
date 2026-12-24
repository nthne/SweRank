#!/usr/bin/env python3
"""Fetch verified raw ZIPs, retaining only required Case3 issue files/snapshots."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import zipfile
from contextlib import ExitStack
from reverse_case3 import dump, read
from remote_zip import RangeReader, download_url


def cli_command(executable=None):
    if executable: return [executable]
    if shutil.which('gh'): return ['gh']
    wrapper = Path(__file__).resolve().parents[1]/'outputs/navigation-ops/github_cli.py'
    if wrapper.is_file(): return [sys.executable, str(wrapper)]
    raise RuntimeError('Install/authenticate GitHub CLI or pass --gh-executable')


def artifact_inventory(command, repository, run, name):
    result = subprocess.run(command+['api',f'repos/{repository}/actions/runs/{run}/artifacts?name={name}&per_page=100'],capture_output=True,timeout=180)
    if result.returncode: raise RuntimeError(f'GitHub CLI failed for {run}/{name}')
    data = json.loads(result.stdout)
    artifacts = sorted((a for a in data['artifacts'] if a['name']==name and not a['expired']),
                       key=lambda a:(a['created_at'],a['id']),reverse=True)
    if not artifacts: raise RuntimeError(f'No unexpired artifact: {run}/{name}')
    return artifacts


def download_group(command, repository, output, group, records, artifacts, full_download=False, snapshots=False):
    run, name = group; destination = output/run/name
    required = {r['instance_id']:r for r in records}
    marker = destination/'.download_complete.json'
    if marker.is_file():
        receipt = read(marker)
        if set(required) <= set(receipt['instance_ids']) and (not snapshots or receipt.get('snapshots')):
            return dict(run_id=run,artifact=name,status='already_downloaded',artifact_id=receipt['artifact_id'])
    # Retries can have different members; inspect each immutable ZIP.
    for artifact in artifacts:
        expected = artifact['digest'].removeprefix('sha256:')
        with ExitStack() as stack:
            if full_download:
                archive = output/'downloads'/f"{artifact['id']}.zip"
                archive.parent.mkdir(parents=True,exist_ok=True)
                if not archive.exists():
                    partial = archive.with_suffix('.partial')
                    with partial.open('wb') as stream:
                        result = subprocess.run(command+['api',f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"],stdout=stream,stderr=subprocess.PIPE,timeout=900)
                    if result.returncode: raise RuntimeError('GitHub artifact download failed')
                    partial.replace(archive)
                with archive.open('rb') as stream:
                    if hashlib.file_digest(stream,'sha256').hexdigest()!=expected: raise ValueError('Saved artifact checksum mismatch')
                verification='full_artifact_sha256_and_member_crc'
            else:
                archive=stack.enter_context(RangeReader(download_url(repository,artifact['id'])))
                verification='selected_member_crc; source_checked_separately; full_artifact_digest_not_checked'
            source=stack.enter_context(zipfile.ZipFile(archive))
            results = {}
            for member in source.namelist():
                path = Path(member)
                if path.name=='result.json' and path.parent.name in required:
                    record = json.loads(source.read(member)); target = required[path.parent.name]
                    if all(str(record.get(k))==str(target[k]) for k in ('instance_id','base_commit','target','target_rank')) and record.get('case')=='case3_no_topk_path':
                        results[path.parent.name] = (member,record)
            if set(results)!=set(required): continue
            keep = set(); snapshot_hashes={}
            for iid, (member, _) in results.items():
                directory = Path(member).parent
                for filename in ('issue.json','result.json','graph.json','ranking.json','snapshot.json'):
                    keep.add((directory/filename).as_posix())
                snap = json.loads(source.read((directory/'snapshot.json').as_posix()))
                snap_name=(directory.parent.parent/'snapshots'/snap['file']).as_posix()
                if snapshots: keep.add(snap_name);snapshot_hashes[snap_name]=snap['sha256']
            for name_in_zip in keep:
                info = source.getinfo(name_in_zip); target_path = (destination/name_in_zip).resolve()
                if destination.resolve() not in target_path.parents or stat.S_ISLNK(info.external_attr>>16):
                    raise ValueError('Unsafe ZIP member')
            for name_in_zip in sorted(keep):
                path = destination/name_in_zip; path.parent.mkdir(parents=True,exist_ok=True)
                temporary = path.with_suffix(path.suffix+'.partial')
                with source.open(name_in_zip) as src, temporary.open('wb') as dst: shutil.copyfileobj(src,dst)
                if name_in_zip in snapshot_hashes:
                    with temporary.open('rb') as stream:
                        if hashlib.file_digest(stream,'sha256').hexdigest()!=snapshot_hashes[name_in_zip]:
                            raise ValueError('Snapshot SHA256 mismatch')
                temporary.replace(path)
            dump(marker,dict(artifact_id=artifact['id'],sha256=expected,verification=verification,snapshots=snapshots,instance_ids=sorted(required),metadata=artifact))
        return dict(run_id=run,artifact=group[1],status='downloaded',artifact_id=artifact['id'],case3=len(required))
    raise ValueError('No artifact version matches every required issue/rank/commit')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,default=Path(__file__).with_name('case3_manifest_588.csv'))
    parser.add_argument('--output',type=Path,default=Path('outputs/case3_raw'))
    parser.add_argument('--repository',default='nthne/SweRank')
    parser.add_argument('--gh-executable');parser.add_argument('--workers',type=int,default=3)
    parser.add_argument('--metadata-only',action='store_true')
    parser.add_argument('--full-download',action='store_true',help='Download entire ZIP and verify its SHA256 instead of selective HTTPS Range reads')
    parser.add_argument('--snapshots',action='store_true',help='Also fetch whole source archives; default uses fetch_case3_sources.py for needed immutable files')
    args = parser.parse_args()
    if not 1<=args.workers<=8: parser.error('--workers must be 1..8')
    with args.manifest.open(encoding='utf-8-sig',newline='') as stream: rows=list(csv.DictReader(stream))
    groups = {}
    for row in rows:
        if row.get('run_id') and row.get('raw_artifact'): groups.setdefault((row['run_id'],row['raw_artifact']),[]).append(row)
    command=cli_command(args.gh_executable); metadata_path=args.output/'artifact_inventory.json'
    metadata=read(metadata_path) if metadata_path.is_file() else {}
    def fetch(group):
        key='/'.join(group)
        return key,metadata.get(key) or artifact_inventory(command,args.repository,*group)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for key,value in pool.map(fetch,sorted(groups)):
            metadata[key]=value;dump(metadata_path,metadata)
    print(json.dumps({'groups':len(groups),'case3':len(rows),'compressed_bytes_latest':sum(metadata['/'.join(g)][0]['size_in_bytes'] for g in groups)}),flush=True)
    if args.metadata_only: return
    log=[]
    def download(group):
        try: return download_group(command,args.repository,args.output,group,groups[group],metadata['/'.join(group)],args.full_download,args.snapshots)
        except Exception as error: return dict(run_id=group[0],artifact=group[1],status='error',error=type(error).__name__+': '+str(error))
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for result in pool.map(download,sorted(groups)):
            log.append(result);dump(args.output/'download_log.json',log);print(json.dumps(result),flush=True)
    if any(r['status']=='error' for r in log): raise SystemExit('Some groups unavailable; see download_log.json')


if __name__=='__main__': main()
