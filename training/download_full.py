"""Download the pinned full dataset only after the Release has a READY receipt."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import io
import json
from pathlib import Path,PurePosixPath
import re
import tarfile
import time
import urllib.error
import urllib.request

HERE=Path(__file__).resolve().parent

def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def fetch(url,path,expected=None):
    if path.exists() and expected and sha(path)==expected:return path
    path.parent.mkdir(parents=True,exist_ok=True);temp=path.with_suffix(path.suffix+'.partial')
    for attempt in range(5):
        try:
            request=urllib.request.Request(url,headers={'User-Agent':'SweRank-qualified-data','Cache-Control':'no-cache'})
            with urllib.request.urlopen(request,timeout=180) as src,temp.open('wb') as dst:
                for block in iter(lambda:src.read(1024*1024),b''):dst.write(block)
            if expected and sha(temp)!=expected:raise ValueError('Download checksum mismatch')
            temp.replace(path);return path
        except (OSError,ValueError,http.client.IncompleteRead):
            if attempt==4:raise RuntimeError('Download failed; cache is safe to resume') from None
            time.sleep(2**attempt)

class Joined(io.RawIOBase):
    def __init__(self,paths):self.paths=iter(paths);self.file=None
    def readable(self):return True
    def readinto(self,b):
        while True:
            if self.file is None:
                p=next(self.paths,None)
                if p is None:return 0
                self.file=p.open('rb')
            n=self.file.readinto(b)
            if n:return n
            self.file.close();self.file=None
    def close(self):
        if self.file:self.file.close()
        super().close()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,default=HERE/'final_data')
    p.add_argument('--cache',type=Path,default=HERE.parent/'outputs/final-data-download');p.add_argument('--workers',type=int,default=4)
    a=p.parse_args();pin=json.loads((HERE/'full_dataset.json').read_text(encoding='utf8'))
    base=f"https://github.com/{pin['repository']}/releases/download/{pin['tag']}/"
    a.cache.mkdir(parents=True,exist_ok=True)
    ready=fetch(base+'READY.json',a.cache/'READY.json')
    manifest=json.loads(ready.read_text(encoding='utf8'))
    if manifest['status']!='READY' or manifest['inventory_sha256']!=pin['inventory_sha256']:raise ValueError('Release is not the pinned READY dataset')
    inventory_path=fetch(base+'file_inventory.json',a.cache/'file_inventory.json',pin['inventory_sha256'])
    inventory={r['path']:r for r in json.loads(inventory_path.read_text(encoding='utf8'))}
    for part in manifest['parts']:
        if not re.fullmatch(r'dataset\.tar\.gz\.part[0-9]+',part['name']):raise ValueError('Invalid part name')
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        list(pool.map(lambda r:fetch(base+r['name'],a.cache/r['name'],r['sha256']),manifest['parts']))
    output=a.output.resolve();output.mkdir(parents=True,exist_ok=True);seen=set()
    with Joined(a.cache/r['name'] for r in manifest['parts']) as raw,io.BufferedReader(raw) as stream,tarfile.open(fileobj=stream,mode='r|gz') as archive:
        for member in archive:
            name=PurePosixPath(member.name)
            if not member.isfile() or member.name not in inventory or member.name in seen or name.parts[0]!='final_data' or '..' in name.parts or '\\' in member.name or ':' in member.name:raise ValueError('Unexpected archive member')
            target=output.joinpath(*name.parts[1:])
            if not target.resolve().is_relative_to(output):raise ValueError('Unsafe output path')
            row=inventory[member.name];target.parent.mkdir(parents=True,exist_ok=True)
            exists=target.exists()
            if exists and (target.is_symlink() or sha(target)!=row['sha256']):raise ValueError('Existing file differs; choose a new output directory: '+str(target))
            temp=target.with_suffix(target.suffix+'.restore');digest=hashlib.sha256()
            with archive.extractfile(member) as src:
                if exists:
                    for block in iter(lambda:src.read(1024*1024),b''):digest.update(block)
                else:
                    with temp.open('wb') as dst:
                        for block in iter(lambda:src.read(1024*1024),b''):digest.update(block);dst.write(block)
            if member.size!=row['bytes'] or digest.hexdigest()!=row['sha256']:raise ValueError('Extracted file checksum mismatch')
            if not exists:temp.replace(target)
            seen.add(member.name)
    if seen!=set(inventory):raise ValueError('Incomplete extracted dataset')
    print(f'Verified {len(seen)} files; 1,202 qualified issues at {output}')

if __name__=='__main__':main()
