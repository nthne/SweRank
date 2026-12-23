"""Publish the verified final_data package as resumable, SHA256-checked Release assets."""
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import datetime,timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import threading
import time

import requests

ROOT=Path(__file__).resolve().parents[1]
REPO='nthne/SweRank'
TAG='qualified-1202-20261223'

def read(p):return json.loads(Path(p).read_text(encoding='utf8'))
def save(p,r):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);t=p.with_suffix(p.suffix+'.tmp')
    t.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    for attempt in range(60):
        try:t.replace(p);return
        except PermissionError:
            if attempt==59:raise
            time.sleep(.1)
def digest(p,secrets=()):
    h=hashlib.sha256();tail=b'';n=max(map(len,secrets),default=1)
    with Path(p).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):
            if any(s in tail+block for s in secrets):raise ValueError('Configured credential found in publication file')
            h.update(block);tail=(tail+block)[-n:]
    return h.hexdigest()

def credential():
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT/'.env',override=False,interpolate=False)
    except ImportError:pass
    r=subprocess.run(['git','credential','fill'],input='protocol=https\nhost=github.com\n\n',text=True,capture_output=True,timeout=30,
                     env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GCM_INTERACTIVE':'Never'})
    values=dict(line.split('=',1) for line in r.stdout.splitlines() if '=' in line)
    if r.returncode or not values.get('password'):raise RuntimeError('Existing Git credential unavailable')
    return values['password']

class API:
    def __init__(self,token):
        self.token=token;self.local=threading.local()
    def call(self,method,path,**kwargs):
        url=path if path.startswith('https://') else 'https://api.github.com'+path
        allowed=('https://api.github.com/repos/'+REPO+'/', 'https://uploads.github.com/repos/'+REPO+'/', 'https://api.github.com/user')
        if url!='https://api.github.com/repos/'+REPO and not url.startswith(allowed):raise ValueError('Unexpected publication endpoint')
        if not hasattr(self.local,'session'):
            self.local.session=requests.Session()
            self.local.session.headers.update(Authorization='Bearer '+self.token,Accept='application/vnd.github+json',**{'User-Agent':'SweRank-qualified-dataset'})
        r=self.local.session.request(method,url,timeout=(30,300),**kwargs)
        if method=='GET' and r.status_code==404:return None
        if r.status_code>=400:raise RuntimeError('Publication HTTP '+str(r.status_code))
        return r.json() if r.content else None
    def assets(self,release):
        result={}
        for page in range(1,20):
            rows=self.call('GET',f'/repos/{REPO}/releases/{release}/assets?per_page=100&page={page}')
            result.update({r['name']:r for r in rows})
            if len(rows)<100:break
        return result

class Volumes:
    def __init__(self,folder):self.folder=folder;self.parts=[];self.file=None;self.used=0
    def write(self,data):
        total=len(data);data=memoryview(data)
        while data:
            if self.file is None or self.used==16*1024**2:
                if self.file:self.file.close()
                name=f'dataset.tar.gz.part{len(self.parts)+1:05d}';self.parts.append(name)
                self.file=(self.folder/name).open('wb');self.used=0
            count=min(len(data),16*1024**2-self.used);self.file.write(data[:count]);data=data[count:];self.used+=count
        return total
    def flush(self):
        if self.file:self.file.flush()
    def close(self):
        if self.file:self.file.close()

class Joined(io.RawIOBase):
    def __init__(self,paths):self.paths=iter(paths);self.file=None
    def readable(self):return True
    def readinto(self,b):
        while True:
            if self.file is None:
                p=next(self.paths,None)
                if p is None:return 0
                self.file=Path(p).open('rb')
            n=self.file.readinto(b)
            if n:return n
            self.file.close();self.file=None
    def close(self):
        if self.file:self.file.close()
        super().close()

def verify(source,folder,api,token):
    cached=folder/'verification.json'
    if cached.exists():return read(cached)
    owner=api.call('GET','/user');repo=api.call('GET','/repos/'+REPO)
    origin=subprocess.check_output(['git','remote','get-url','origin'],cwd=ROOT,text=True).strip()
    if origin!='https://github.com/'+REPO+'.git' or owner['login']!=repo['owner']['login'] or not repo['permissions']['push']:
        raise ValueError('Destination ownership verification failed')
    if read(source/'audit/validation.json')['status']!='PASS' or read(source/'audit/selected_paths_validation.json')['status']!='PASS':raise ValueError('Dataset validation missing')
    manifest=read(source/'manifest.json')
    if manifest['qualified_unique_issues']!=1202:raise ValueError('Unexpected cohort')
    expected=read(source/'checksums.json');secrets={token}
    secrets.update(v for k,v in os.environ.items() if any(w in k.upper() for w in ['TOKEN','API_KEY','PASSWORD','SECRET']) and len(v)>=12)
    secrets=[v.encode() for v in secrets if len(v)>=12];inventory=[]
    files=sorted(p for p in source.rglob('*') if p.is_file())
    if {p.relative_to(source).as_posix() for p in files}!=set(expected)|{'checksums.json','audit/validation.json'}:raise ValueError('Unexpected files in frozen dataset')
    for i,p in enumerate(files,1):
        if p.is_symlink() or any(n=='.env' or n.startswith('.env.') for n in p.relative_to(source).parts):raise ValueError('Forbidden publication member')
        h=digest(p,secrets);name=p.relative_to(source).as_posix()
        if name in expected and expected[name]!=h:raise ValueError('Frozen dataset checksum changed: '+name)
        inventory.append({'path':'final_data/'+name,'bytes':p.stat().st_size,'sha256':h})
        if i%100==0:save(folder/'progress.json',{'status':'RUNNING','stage':'verify_source','files':i,'total_files':len(files)})
    save(folder/'file_inventory.json',inventory)
    result={'status':'PASS','source_files':len(inventory),'source_bytes':sum(r['bytes'] for r in inventory),'credential_matches':0,'environment_files':0,
            'destination':REPO,'owner':owner['login'],'same_account_as_owner':True,'repository_private':repo['private'],
            'inventory_sha256':digest(folder/'file_inventory.json'),'qualified_issues':1202,'verified_at_utc':datetime.now(timezone.utc).isoformat()}
    save(cached,result);return result

def prepare(source,folder,verification):
    p=folder/'archive.json'
    if p.exists():return read(p)
    save(folder/'progress.json',{'status':'RUNNING','stage':'prepare_archive'})
    volumes=Volumes(folder)
    try:
        with gzip.GzipFile(fileobj=volumes,mode='wb',mtime=0,compresslevel=1) as gz,tarfile.open(fileobj=gz,mode='w|',dereference=True) as archive:
            for r in read(folder/'file_inventory.json'):
                path=source/Path(r['path']).relative_to('final_data');info=archive.gettarinfo(str(path),arcname=r['path'])
                info.uid=info.gid=0;info.uname=info.gname='dataset';info.mtime=0;info.mode=0o644
                with path.open('rb') as f:archive.addfile(info,f)
    finally:volumes.close()
    parts=[{'name':n,'bytes':(folder/n).stat().st_size,'sha256':digest(folder/n)} for n in volumes.parts]
    expected={r['path']:r for r in read(folder/'file_inventory.json')};seen=set()
    with Joined(folder/r['name'] for r in parts) as raw,io.BufferedReader(raw) as stream,tarfile.open(fileobj=stream,mode='r|gz') as archive:
        for member in archive:
            if not member.isfile() or member.name not in expected or member.name in seen:raise ValueError('Archive inventory mismatch')
            with archive.extractfile(member) as f:h=hashlib.file_digest(f,'sha256').hexdigest()
            if h!=expected[member.name]['sha256'] or member.size!=expected[member.name]['bytes']:raise ValueError('Archive differs from verified source')
            seen.add(member.name)
    if seen!=set(expected):raise ValueError('Archive missing files')
    result={'tag':TAG,'repository':REPO,'format':'Concatenated gzip tar volumes; extract final_data/','parts':parts,
            'inventory_sha256':verification['inventory_sha256'],'qualified_issues':1202,'source_files':len(seen)}
    save(p,result);return result

def publish(folder,manifest,api,target,workers):
    marker='Dataset inventory SHA256: '+manifest['inventory_sha256']
    release=api.call('GET',f'/repos/{REPO}/releases/tags/{TAG}')
    if release is None:
        release=api.call('POST',f'/repos/{REPO}/releases',json={'tag_name':TAG,'target_commitish':target,'name':'Qualified training data — 1,202 issues',
                 'body':'UPLOAD IN PROGRESS. Use only after READY.json is present.\n\n'+marker,'draft':False,'prerelease':True})
    if marker not in release['body']:raise ValueError('Existing Release has a different dataset identity')
    existing=api.assets(release['id'])
    if 'READY.json' in existing:
        save(folder/'publication.json',{'status':'READY','release_url':release['html_url'],'qualified_issues':1202});return
    files=manifest['parts']+[{'name':'file_inventory.json','bytes':(folder/'file_inventory.json').stat().st_size,'sha256':manifest['inventory_sha256']}]
    uploaded=[]
    def upload(row):
        path=folder/row['name'];asset=existing.get(row['name'])
        if digest(path)!=row['sha256']:raise ValueError('Prepared part changed')
        for attempt in range(6):
            try:
                if asset and asset['state']!='uploaded':
                    # Only our own unpublished starter stub is disposable; uploaded bytes are immutable.
                    api.call('DELETE',f"/repos/{REPO}/releases/assets/{asset['id']}");asset=None
                if asset is None:
                    with path.open('rb') as f:asset=api.call('POST',release['upload_url'].split('{')[0],params={'name':row['name']},headers={'Content-Type':'application/octet-stream'},data=f)
                if asset['state']!='uploaded' or asset['size']!=row['bytes'] or asset.get('digest')!='sha256:'+row['sha256']:raise ValueError('Remote part checksum mismatch')
                return row
            except (requests.RequestException,RuntimeError,OSError):
                if attempt==5:raise
                time.sleep(min(60,2**(attempt+2)));asset=api.assets(release['id']).get(row['name'])
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for future in as_completed([pool.submit(upload,row) for row in files]):
            uploaded.append(future.result());save(folder/'progress.json',{'status':'RUNNING','stage':'upload','verified_assets':len(uploaded),'total_assets':len(files),'release_url':release['html_url']})
            print('VERIFIED',len(uploaded),len(files),flush=True)
    remote=api.assets(release['id'])
    for r in files:
        a=remote[r['name']]
        if a['state']!='uploaded' or a['size']!=r['bytes'] or a.get('digest')!='sha256:'+r['sha256']:raise ValueError('Final remote inventory verification failed')
    ready={'status':'READY',**manifest,'release_url':release['html_url']}
    save(folder/'READY.json',ready)
    with (folder/'READY.json').open('rb') as f:
        a=api.call('POST',release['upload_url'].split('{')[0],params={'name':'READY.json'},headers={'Content-Type':'application/json'},data=f)
    if a.get('digest')!='sha256:'+digest(folder/'READY.json'):raise ValueError('READY digest mismatch')
    api.call('PATCH',f"/repos/{REPO}/releases/{release['id']}",json={'body':'READY — 1,202 qualified issues (548 Case1, 339 Case2, 315 LLM-selected Case3). Download with training/download_full.py; checksums verified.\n\n'+marker,'prerelease':False})
    save(folder/'publication.json',ready);save(folder/'progress.json',{'status':'COMPLETE','stage':'finished','release_url':release['html_url']})

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--verify-only',action='store_true');p.add_argument('--prepare-only',action='store_true');p.add_argument('--target',default='experiment/case3-reverse-recovery');p.add_argument('--workers',type=int,default=6)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True);token=credential();api=API(token)
    try:
        v=verify(a.source.resolve(),a.output,api,token);print(json.dumps(v),flush=True)
        if not a.verify_only:
            m=prepare(a.source.resolve(),a.output,v)
            if not a.prepare_only:publish(a.output,m,api,a.target,a.workers)
    except Exception as error:
        save(a.output/'progress.json',{'status':'ERROR','error':type(error).__name__+': '+str(error)});raise
