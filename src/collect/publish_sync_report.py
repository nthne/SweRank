"""Prepare a portable final review snapshot and publish verified summary assets."""
import argparse
import base64
from datetime import datetime,timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

from navigation_resume import read,write
from local_env import load_local_env
from publish_crawl_dataset import Publisher,checked_hash,secret_values

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'case3_recovery'))
from consolidate_progress import load_state,verify_selected


def token_from_git():
    load_local_env()
    result=subprocess.run(['git','credential','fill'],input='protocol=https\nhost=github.com\n\n',text=True,capture_output=True,timeout=30,
                          env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GCM_INTERACTIVE':'Never'})
    values=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
    if result.returncode or not values.get('password'):raise RuntimeError('Git publication credential unavailable')
    return values['password']


def prepare(root,folder,token):
    if (folder/'snapshot_manifest.json').exists():return read(folder/'snapshot_manifest.json')
    folder.mkdir(parents=True,exist_ok=True);payload=folder/'payload';payload.mkdir(exist_ok=True)
    totals=read(root/'crawl_totals.json');config=read(root/'progress_config.json');rows,origins=load_state(config)
    production=[];teacher=[];verified=0;functions=0
    excluded={name.lower() for name in read(ROOT/'server_crawl_5000/exclusions.json')['excluded_repos']}
    files=[]
    for iid,row in rows.items():
        origin=origins[iid];files.append((origin/'issues'/f'{iid}.json','reviews/issues/'+iid+'.json'))
        for name in ['issue_context.json','reviews.jsonl','candidates.jsonl','accepted.json','final_decisions.json']:
            path=origin/iid/name
            if path.exists():files.append((path,'reviews/'+iid+'/'+name))
        selected=row.get('selected')
        if not selected:continue
        functions+=verify_selected(row,origin);verified+=1
        if row['repo'].lower() in excluded:continue
        context=read(origin/iid/'issue_context.json');nodes={n['id']:n for n in context['nodes']};pairs=set(zip(selected['nodes'],selected['nodes'][1:]))
        item={'schema':'case3-selected-oracle-path-v2','instance_id':iid,'repo':row['repo'],'issue_number':row['issue_number'],
              'issue_url':row['issue_url'],'pr_url':row['pr_url'],'base_commit':row['base_commit'],'query':context['issue'],
              'target_proxy':row['target'],'nodes':[nodes[n] for n in selected['nodes']],
              'edges':[e for e in context['edges'] if (e['source'],e['target']) in pairs],
              'hops':selected['hops'],'llm_score':selected['score'],'reason':row.get('quality_reason') or selected['reason'],
              'edge_evidence':selected['edge_evidence'],'function_links':selected['function_links'],
              'scope':'production_auxiliary' if selected['production_path'] else 'teacher_test_or_unranked',
              'oracle_only':True,'groundtruth':'single_modified_function_proxy_unverified_causality','review_policy':row['review_policy']}
        (production if selected['production_path'] else teacher).append(item)
    if len(production)!=totals['case3_production_after_exclusions'] or len(teacher)!=totals['case3_teacher_only_after_exclusions']:raise ValueError('Review export count differs from aggregate')
    for name,items in [('selected_production_auxiliary.jsonl',production),('selected_teacher_only.jsonl',teacher)]:
        path=payload/name;path.write_text(''.join(json.dumps(item,ensure_ascii=False)+'\n' for item in items),encoding='utf8');files.append((path,name))
    for name in ['crawl_totals.json','all_qualified_issues.csv','all_qualified_including_teacher.csv','case3_llm_selected.csv','case3_training_ready.csv','case3_llm_review_history.csv','case3_all_progress.csv','new_server_case3_structural_summary.json']:
        path=payload/name;shutil.copy2(root/name,path);files.append((path,'reports/'+name))
    for path in (ROOT/'src/collect').glob('*.py'):files.append((path,'collector_sources/'+path.name))
    for path in (ROOT/'case3_recovery').glob('*.py'):files.append((path,'case3_collector_sources/'+path.name))
    secrets=secret_values(token);inventory=[]
    for path,name in files:
        if path.name=='.env' or path.name.startswith('.env.'):raise ValueError('Environment file in snapshot')
        inventory.append({'path':name,'bytes':path.stat().st_size,'sha256':checked_hash(path,secrets)})
    archive=folder/'case3-review-20261223.tar.gz'
    with tarfile.open(archive,'w:gz',compresslevel=3) as output:
        for path,name in files:output.add(path,arcname=name,recursive=False)
    with tarfile.open(archive) as source:
        for member,expected in zip(source,inventory):
            if member.name!=expected['path'] or member.size!=expected['bytes']:raise ValueError('Review archive inventory mismatch')
            with source.extractfile(member) as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=expected['sha256']:raise ValueError('Review snapshot changed while preparing')
    write(folder/'case3-review-20261223.inventory.json',inventory)
    assets=[archive,folder/'case3-review-20261223.inventory.json']
    copies={'all_qualified_issues.csv':'all-qualified-20261223.csv','all_qualified_including_teacher.csv':'all-qualified-including-teacher-20261223.csv',
            'case3_llm_selected.csv':'case3-selected-20261223.csv','case3_training_ready.csv':'case3-training-ready-20261223.csv','crawl_totals.json':'summary-20261223.json'}
    for source,name in copies.items():shutil.copy2(payload/source,folder/name);assets.append(folder/name)
    manifest={'snapshot_id':'sync-20261222-final','created_at_utc':datetime.now(timezone.utc).isoformat(),
              'totals':totals,'assets':[{'name':path.name,'bytes':path.stat().st_size,'sha256':checked_hash(path,secrets)} for path in assets],
              'selected_paths_independently_verified':verified,'function_occurrences_verified':functions,'verification_errors':[],
              'source_scope':'29 immutable server batches + primary report + completed local crawl; updated issue-relevance-v1 review labels.'}
    write(folder/'snapshot_manifest.json',manifest);return manifest


def put_file(client,key,content,message,mutable=False):
    old=client.call('GET','/contents/'+key+'?ref='+client.branch)
    expected=hashlib.sha1(b'blob '+str(len(content)).encode()+b'\0'+content).hexdigest()
    if old and old['sha']==expected:return old
    if old and not mutable:raise ValueError('Refusing to replace immutable summary')
    request={'message':message,'content':base64.b64encode(content).decode(),'branch':client.branch}
    if old:request['sha']=old['sha']
    result=client.call('PUT','/contents/'+key,json=request)
    if result['content']['sha']!=expected:raise ValueError('Summary Git blob identity mismatch')
    return result


def validate_evidence(root):
    ownership=read(root/'publication_ownership_verification.json');export=read(root/'publication_export_verification.json')
    if not ownership['same_account_as_owner'] or not ownership['permissions']['push'] or export['status']!='PASS':raise ValueError('Publication evidence is incomplete')


def publish_csv_summary(root,folder,manifest,token):
    validate_evidence(root)
    client=Publisher(token);prefix='local_crawl/summaries/sync-20261222-final/'
    expected={asset['name']:asset for asset in manifest['assets']}
    copies={'crawl_totals.json':'summary-20261223.json','all_qualified_issues.csv':'all-qualified-20261223.csv',
            'all_qualified_including_teacher.csv':'all-qualified-including-teacher-20261223.csv',
            'case3_llm_selected.csv':'case3-selected-20261223.csv','case3_training_ready.csv':'case3-training-ready-20261223.csv'}
    verified=[]
    for name,asset_name in copies.items():
        path=folder/'payload'/name
        if checked_hash(path,secret_values(token))!=expected[asset_name]['sha256']:raise ValueError('Prepared CSV changed')
        result=put_file(client,prefix+name,path.read_bytes(),'Store verified crawl summary '+name)
        verified.append({'path':prefix+name,'sha256':expected[asset_name]['sha256']})
    record={'status':'SUMMARY_READY','snapshot_id':manifest['snapshot_id'],'files':verified,
            'branch':client.branch,'source_totals':manifest['totals'],
            'raw_dataset_status':'Separate publication receipt required; CSV publication does not imply raw assets are complete.'}
    write(folder/'summary_publication.json',record);return record


def publish(root,folder,manifest,token):
    validate_evidence(root)
    base=read(root/'publication/local1400-20261222T133000Z/publication.json')
    if base['status']!='READY':raise ValueError('Base raw dataset has not been verified remotely')
    client=Publisher(token);release=client.call('GET','/releases/'+str(base['release_id']))
    existing={asset['name']:asset for asset in client.call('GET','/releases/'+str(base['release_id'])+'/assets?per_page=100')}
    verified=[]
    for asset in manifest['assets']:
        path=folder/asset['name']
        if checked_hash(path,secret_values(token))!=asset['sha256']:raise ValueError('Prepared report asset changed')
        remote=existing.get(asset['name'])
        if remote is None:
            with path.open('rb') as stream:remote=client.call('POST',release['upload_url'].split('{')[0],params={'name':path.name},headers={'Content-Type':'application/octet-stream'},data=stream)
        remote=client.call('GET','/releases/assets/'+str(remote['id']))
        if remote['size']!=asset['bytes'] or remote.get('digest')!='sha256:'+asset['sha256']:raise ValueError('Review report asset verification failed')
        verified.append(dict(asset,asset_id=remote['id']))
    record={'status':'READY',**manifest,'release_id':base['release_id'],'release_url':base['release_url'],'assets':verified,'base_batch_id':base['batch_id']}
    client.put_json('local_crawl/review_extensions/sync-20261222-final.json',record,'Publish verified Case 3 review and combined crawl totals')
    prefix='local_crawl/summaries/sync-20261222-final/'
    publish_csv_summary(root,folder,manifest,token)
    latest={'status':'READY','snapshot_id':manifest['snapshot_id'],'summary_path':prefix+'crawl_totals.json','qualified_csv':prefix+'all_qualified_issues.csv',
            'case3_csv':prefix+'case3_llm_selected.csv','release_url':base['release_url'],'production_issues':manifest['totals']['qualified_unique_production'],
            'including_teacher':manifest['totals']['qualified_unique_including_teacher'],'release_batches':manifest['totals']['release_batches_restored']}
    put_file(client,'local_crawl/latest.json',json.dumps(latest,sort_keys=True,indent=2).encode(),'Update verified local/remote crawl summary',mutable=True)
    write(folder/'publication.json',record);return record


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',type=Path,required=True)
    mode=parser.add_mutually_exclusive_group();mode.add_argument('--prepare-only',action='store_true');mode.add_argument('--summary-only',action='store_true')
    args=parser.parse_args();root=args.root.resolve();folder=root/'final-report-publication';token=token_from_git()
    snapshot=prepare(root,folder,token)
    print(json.dumps({'prepared_assets':len(snapshot['assets']),'bytes':sum(a['bytes'] for a in snapshot['assets']),'selected_paths_verified':snapshot['selected_paths_independently_verified']}),flush=True)
    if args.summary_only:print(publish_csv_summary(root,folder,snapshot,token)['status'],flush=True)
    elif not args.prepare_only:print(publish(root,folder,snapshot,token)['release_url'],flush=True)
