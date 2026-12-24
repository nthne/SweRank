"""Restore immutable Release batches with per-part and per-file checksum checks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path,PurePosixPath
import re
import shutil
import subprocess
import tarfile
import time

import requests
from local_env import load_local_env
from navigation_resume import read,write


def digest(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def github_token():
    load_local_env()
    token=os.environ.get('SWERANK_UPLOAD_TOKEN') or os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    if token:return token
    result=subprocess.run(['git','credential','fill'],input='protocol=https\nhost=github.com\n\n',
                          text=True,capture_output=True,timeout=30,
                          env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GCM_INTERACTIVE':'Never'})
    fields=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
    if result.returncode or not fields.get('password'):raise RuntimeError('GitHub credential unavailable')
    return fields['password']


def download(asset,folder,token):
    name=asset['name']
    if not re.fullmatch(r'dataset\.tar\.gz\.part\d{5}|archive\.json|file_inventory\.json',name):raise ValueError('Invalid asset name')
    target=folder/name
    if target.exists() and target.stat().st_size==asset['bytes'] and digest(target)==asset['sha256']:return target
    temporary=target.with_suffix(target.suffix+'.tmp')
    headers={'Authorization':'Bearer '+token,'Accept':'application/octet-stream','User-Agent':'SweRank-crawl-sync'}
    for attempt in range(5):
        try:
            with requests.get('https://api.github.com/repos/nthne/SweRank/releases/assets/'+str(asset['asset_id']),
                              headers=headers,stream=True,timeout=(30,180)) as response:
                if response.status_code>=400:raise RuntimeError('Release asset HTTP '+str(response.status_code))
                hasher=hashlib.sha256();size=0
                with temporary.open('wb') as stream:
                    for block in response.iter_content(1024*1024):
                        if block:stream.write(block);hasher.update(block);size+=len(block)
            if size!=asset['bytes'] or hasher.hexdigest()!=asset['sha256']:raise ValueError('Release asset checksum mismatch: '+name)
            temporary.replace(target);return target
        except (requests.RequestException,OSError,ValueError,RuntimeError):
            if attempt==4:raise
            time.sleep(min(30,2**(attempt+1)))


class Parts(io.RawIOBase):
    def __init__(self,paths):self.paths=iter(paths);self.stream=None
    def readable(self):return True
    def readinto(self,buffer):
        while True:
            if self.stream is None:
                path=next(self.paths,None)
                if path is None:return 0
                self.stream=path.open('rb')
            count=self.stream.readinto(buffer)
            if count:return count
            self.stream.close();self.stream=None
    def close(self):
        if self.stream:self.stream.close()
        super().close()


def destination(root,name,prefixes):
    path=PurePosixPath(name)
    if (path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name
            or not any(name.startswith(prefix+'/') for prefix in prefixes)
            or path.name=='.env' or path.name.startswith('.env.')):raise ValueError('Unsafe or unexpected archive member')
    target=root.joinpath(*path.parts)
    if not target.resolve().is_relative_to(root.resolve()):raise ValueError('Archive path escapes output')
    return target


def restore(root,folder,record):
    manifest=read(folder/'archive.json')
    if manifest!=record['archive_manifest']:raise ValueError('Archive manifest differs from Git record')
    if digest(folder/'file_inventory.json')!=manifest['file_inventory_sha256']:raise ValueError('Inventory checksum mismatch')
    inventory=read(folder/'file_inventory.json');by_path={row['path']:row for row in inventory}
    if len(by_path)!=len(inventory):raise ValueError('Duplicate inventory member')
    prefixes={row['path'] for row in manifest['repositories']};seen=set()
    with Parts([folder/part['name'] for part in manifest['parts']]) as raw,io.BufferedReader(raw) as stream:
        with tarfile.open(fileobj=stream,mode='r|gz') as archive:
            for member in archive:
                if not member.isfile() or member.name not in by_path or member.name in seen:raise ValueError('Archive inventory mismatch')
                item=by_path[member.name];target=destination(root,member.name,prefixes);target.parent.mkdir(parents=True,exist_ok=True)
                if target.exists():
                    if target.stat().st_size!=item['bytes'] or digest(target)!=item['sha256']:raise ValueError('Conflicting restored file: '+member.name)
                else:
                    temporary=target.with_name(target.name+'.restore-tmp');hasher=hashlib.sha256()
                    with archive.extractfile(member) as source,temporary.open('wb') as output:
                        for block in iter(lambda:source.read(1024*1024),b''):output.write(block);hasher.update(block)
                    if member.size!=item['bytes'] or hasher.hexdigest()!=item['sha256']:raise ValueError('Extracted source checksum mismatch')
                    temporary.replace(target)
                seen.add(member.name)
    if seen!=set(by_path):raise ValueError('Missing restored members')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifests',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=4)
    args=parser.parse_args();token=github_token();records=read(args.manifests);root=args.output.resolve();root.mkdir(parents=True,exist_ok=True)
    for index,record in enumerate(records,1):
        batch=record['batch_id']
        if record['status']!='READY' or not re.fullmatch(r'crawl5000-[0-9TZ]+',batch):raise ValueError('Invalid batch identity')
        receipt=root/'receipts'/(batch+'.json')
        if receipt.exists():
            if read(receipt)!=record:raise ValueError('Receipt differs from remote batch')
            print('CACHED',index,len(records),batch,flush=True);continue
        folder=root/'downloads'/batch;folder.mkdir(parents=True,exist_ok=True)
        required=record['archive_manifest']['source_bytes']+sum(asset['bytes'] for asset in record['assets'])
        if shutil.disk_usage(root).free<required+1024**3:raise RuntimeError('Insufficient free space for verified restore')
        write(root/'sync_progress.json',{'status':'RUNNING','stage':'download','batch':batch,'batch_index':index,'total_batches':len(records)})
        with ThreadPoolExecutor(max_workers=args.workers) as executor:list(executor.map(lambda asset:download(asset,folder,token),record['assets']))
        write(root/'sync_progress.json',{'status':'RUNNING','stage':'restore','batch':batch,'batch_index':index,'total_batches':len(records)})
        restore(root,folder,record);write(receipt,record)
        # Delete only our checksum-verified download cache after the restored copy is durable.
        for asset in record['assets']:
            path=(folder/asset['name']).resolve()
            if not path.is_relative_to((root/'downloads').resolve()):raise ValueError('Unsafe download cache path')
            if asset['name'].startswith('dataset.tar.gz.part'):path.unlink()
        print('RESTORED',index,len(records),batch,flush=True)
    write(root/'sync_progress.json',{'status':'COMPLETE','total_batches':len(records)})


if __name__=='__main__':main()
