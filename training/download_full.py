"""Download the pinned full dataset only after the Release has a READY receipt."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import http.client
import io
import json
from pathlib import Path,PurePosixPath
import re
import shutil
import tarfile
import time
import urllib.error
import urllib.request

HERE=Path(__file__).resolve().parent
FATAL_ERRNOS={errno.ENOSPC,errno.EDQUOT,errno.EROFS,errno.EACCES,errno.EPERM}

def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def ensure_free_space(path,needed_bytes,label):
    if needed_bytes<=0:return
    target=Path(path).resolve()
    while not target.exists() and target!=target.parent:target=target.parent
    free=shutil.disk_usage(target).free
    if free<needed_bytes:
        raise RuntimeError(
            f'Insufficient free disk space for {label} at {target}: '
            f'need {needed_bytes/1e9:.2f} GB, have {free/1e9:.2f} GB. '
            'Free space or pass --cache/--output on another drive.'
        )

def is_verified_output(output,inventory):
    for name,row in inventory.items():
        parts=PurePosixPath(name).parts
        if parts[0]!='final_data':return False
        target=output.joinpath(*parts[1:])
        if not target.is_file() or target.is_symlink() or target.stat().st_size!=row['bytes']:return False
    return True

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
        except (OSError,ValueError,http.client.IncompleteRead) as exc:
            if isinstance(exc,OSError) and exc.errno in FATAL_ERRNOS:
                temp.unlink(missing_ok=True)
                raise RuntimeError(f'Download aborted for {path.name}: {exc}') from exc
            if attempt==4:
                temp.unlink(missing_ok=True)
                raise RuntimeError(f'Download failed for {path.name} ({type(exc).__name__}: {exc}); cache is safe to resume') from exc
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
    output=a.output.resolve()
    if output.exists() and is_verified_output(output,inventory):
        print(f'Output directory already contains all {len(inventory)} files with expected sizes at {output}; run validate_final_data.py --hashes to verify SHA256.')
        return
    missing_bytes=sum(int(r.get('bytes',16*1024**2)) for r in manifest['parts'] if not (a.cache/r['name']).exists())
    if missing_bytes:
        ensure_free_space(a.cache,missing_bytes+64*1024**2,'archive part cache')
    output.mkdir(parents=True,exist_ok=True)
    missing_extract_bytes=sum(int(r['bytes']) for name,r in inventory.items() if not output.joinpath(*PurePosixPath(name).parts[1:]).exists())
    if missing_extract_bytes:
        ensure_free_space(output,missing_extract_bytes+64*1024**2,'dataset extraction')
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        list(pool.map(lambda r:fetch(base+r['name'],a.cache/r['name'],r['sha256']),manifest['parts']))
    seen=set()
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
