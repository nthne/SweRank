"""Publish an allowlisted local dataset as verified immutable Release assets."""
import argparse
import base64
from datetime import datetime,timezone
import gzip
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import re
import sys
import tarfile
import time
import subprocess

import requests
from navigation_resume import read,write
from sync_release_batches import github_token,Parts,digest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'server_crawl_5000'))
from sync_results import PartWriter


def secret_values(token):
    values={token}
    for key,value in os.environ.items():
        if any(word in key.upper() for word in ('TOKEN','API_KEY','PASSWORD','SECRET')) and len(value)>=12:values.add(value)
    return [value.encode('utf8') for value in values if len(value)>=12]


def checked_hash(path,secrets):
    hasher=hashlib.sha256();tail=b'';length=max(map(len,secrets),default=1)
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):
            content=tail+block
            if any(secret in content for secret in secrets):raise ValueError('Configured credential found in publication file: '+path.name)
            hasher.update(block);tail=content[-length:]
    return hasher.hexdigest()


def prepare(files,folder,batch,secrets):
    if (folder/'archive.json').exists():return read(folder/'archive.json')
    folder.mkdir(parents=True,exist_ok=True);inventory=[];seen=set()
    for record in files:
        name=record['path'];relative=PurePosixPath(name);path=Path(record['source']).resolve()
        if (relative.is_absolute() or '..' in relative.parts or '\\' in name or ':' in name
                or relative.name=='.env' or relative.name.startswith('.env.') or name in seen
                or not path.is_relative_to(ROOT.resolve()) or path.is_symlink()):raise ValueError('Unsafe publication allowlist entry')
        inventory.append({'path':name,'bytes':path.stat().st_size,'sha256':checked_hash(path,secrets)});seen.add(name)
    write(folder/'file_inventory.json',inventory)
    writer=PartWriter(folder,128*1024*1024)
    try:
        with gzip.GzipFile(fileobj=writer,mode='wb',mtime=0,compresslevel=3) as compressed:
            with tarfile.open(fileobj=compressed,mode='w|') as archive:
                for record in files:archive.add(record['source'],arcname=record['path'],recursive=False)
    finally:writer.close()
    parts=[{'name':name,'bytes':(folder/name).stat().st_size,'sha256':digest(folder/name)} for name in writer.parts]
    expected={row['path']:row for row in inventory};restored=set()
    with Parts([folder/row['name'] for row in parts]) as raw:
        import io
        with io.BufferedReader(raw) as stream,tarfile.open(fileobj=stream,mode='r|gz') as archive:
            for member in archive:
                if not member.isfile() or member.name in restored or member.name not in expected:raise ValueError('Publication archive inventory mismatch')
                with archive.extractfile(member) as source:
                    hasher=hashlib.sha256()
                    for block in iter(lambda:source.read(1024*1024),b''):hasher.update(block)
                row=expected[member.name]
                if row['bytes']!=member.size or row['sha256']!=hasher.hexdigest():raise ValueError('Publication source changed during preparation')
                restored.add(member.name)
    if restored!=set(expected):raise ValueError('Publication archive is incomplete')
    manifest={'schema':'local-crawl-publication-v1','batch_id':batch,'format':'concatenated gzip-compressed tar volumes',
              'created_at_utc':datetime.now(timezone.utc).isoformat(),'source_files':len(files),
              'source_bytes':sum(row['bytes'] for row in inventory),'parts':parts,
              'file_inventory_sha256':digest(folder/'file_inventory.json'),
              'protocol':read(ROOT/'outputs/navigation-local-20261210/raw/master-shard-0/config.json')}
    write(folder/'archive.json',manifest);return manifest


class Publisher:
    def __init__(self,token):
        self.session=requests.Session();self.session.headers.update(Authorization='Bearer '+token,Accept='application/vnd.github+json',**{'User-Agent':'SweRank-local-data-publication'})
        self.root='https://api.github.com/repos/nthne/SweRank';self.branch='crawl/server-5000-manifests'
    def call(self,method,path,**options):
        url=path if path.startswith('https:') else self.root+path
        if not url.startswith(('https://api.github.com/repos/nthne/SweRank/','https://uploads.github.com/repos/nthne/SweRank/')):raise ValueError('Unexpected publication host')
        response=self.session.request(method,url,timeout=(30,900),**options)
        if response.status_code==404 and method=='GET':return None
        if response.status_code>=400:
            try:message=response.json().get('message','')
            except ValueError:message=''
            safe_messages={'Resource not accessible by personal access token','Bad credentials','Not Found','Validation Failed','Resource not accessible by integration'}
            suffix='; '+message if message in safe_messages else ''
            raise RuntimeError('GitHub publication HTTP '+str(response.status_code)+suffix)
        return response.json() if response.content else None
    def put_json(self,path,value,message):
        content=json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2).encode('utf8')
        old=self.call('GET','/contents/'+path+'?ref='+self.branch)
        if old:
            if base64.b64decode(old['content'])!=content:raise ValueError('Refusing to overwrite a different published record')
            return old
        result=self.call('PUT','/contents/'+path,json={'message':message,'content':base64.b64encode(content).decode(),'branch':self.branch})
        verified=self.call('GET','/contents/'+path+'?ref='+self.branch)
        if base64.b64decode(verified['content'])!=content:raise ValueError('Git record verification failed')
        return result
    def publish(self,folder,manifest):
        tag=manifest['batch_id'];release=self.call('GET','/releases/tags/'+tag)
        if release is None:
            release=self.call('POST','/releases',json={'tag_name':tag,'target_commitish':'main','name':tag,
                 'body':'Verified local SweRank issue/PR records, exact-commit sources, graphs, rankings and review metadata. See archive.json and file_inventory.json.',
                 'draft':False,'prerelease':True})
        assets={}
        for page in range(1,100):
            rows=self.call('GET',f"/releases/{release['id']}/assets?per_page=100&page={page}")
            assets.update({row['name']:row for row in rows})
            if len(rows)<100:break
        verified=[]
        paths=[folder/row['name'] for row in manifest['parts']]+[folder/'file_inventory.json',folder/'archive.json']
        for index,path in enumerate(paths,1):
            expected=digest(path);asset=assets.get(path.name)
            frozen=next((part['sha256'] for part in manifest['parts'] if part['name']==path.name),None)
            if path.name=='file_inventory.json':frozen=manifest['file_inventory_sha256']
            if frozen and frozen!=expected:raise ValueError('Local publication bytes changed after preparation')
            if asset and asset['state']!='uploaded':raise ValueError('An interrupted asset requires explicit recovery: '+path.name)
            if asset is None:
                print('UPLOAD',index,len(paths),path.name,path.stat().st_size,flush=True)
                with path.open('rb') as stream:asset=self.call('POST',release['upload_url'].split('{')[0],params={'name':path.name},headers={'Content-Type':'application/octet-stream'},data=stream)
            remote=self.call('GET','/releases/assets/'+str(asset['id']))
            if remote['state']!='uploaded' or remote['size']!=path.stat().st_size:raise ValueError('Remote asset incomplete')
            if remote.get('digest')!='sha256:'+expected:raise ValueError('Remote asset digest differs from local bytes')
            verified.append({'name':path.name,'asset_id':remote['id'],'bytes':remote['size'],'sha256':expected})
            write(folder/'upload_progress.json',{'status':'RUNNING','verified_assets':len(verified),'total_assets':len(paths),'batch_id':tag})
        record={'status':'READY','schema':'local-crawl-publication-v1','batch_id':tag,'release_id':release['id'],
                'release_url':release['html_url'],'assets':verified,'archive_manifest':manifest}
        self.put_json('local_crawl/batches/'+tag+'.json',record,'Publish verified local crawl '+tag)
        write(folder/'publication.json',record);write(folder/'upload_progress.json',{'status':'COMPLETE','verified_assets':len(verified),'total_assets':len(paths),'release_url':release['html_url']})
        return record


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--files',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--batch-id',required=True);parser.add_argument('--prepare-only',action='store_true')
    parser.add_argument('--credential-helper',action='store_true',help='Use the existing Git credential helper for repository writes')
    args=parser.parse_args()
    if not re.fullmatch(r'local1400-[0-9TZ]+',args.batch_id):raise ValueError('Invalid local publication ID')
    if args.credential_helper:
        result=subprocess.run(['git','credential','fill'],input='protocol=https\nhost=github.com\n\n',text=True,capture_output=True,timeout=30,
                              env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GCM_INTERACTIVE':'Never'})
        fields=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
        if result.returncode or not fields.get('password'):raise RuntimeError('Git credential unavailable for publication')
        token=fields['password']
    else:token=github_token()
    manifest=prepare(read(args.files),args.output,args.batch_id,secret_values(token))
    print(json.dumps({'prepared_files':manifest['source_files'],'parts':len(manifest['parts']),'compressed_bytes':sum(p['bytes'] for p in manifest['parts'])}),flush=True)
    if not args.prepare_only:
        for attempt in range(5):
            try:
                record=Publisher(token).publish(args.output,manifest);print(record['release_url'],flush=True);break
            except (requests.RequestException,OSError):
                if attempt==4:raise
                time.sleep(min(30,2**(attempt+2)))


if __name__=='__main__':main()
