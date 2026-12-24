"""Validate restored Release issue identities, protocol and native path eligibility."""
import argparse
import collections
import json
from pathlib import Path
import time

from navigation_resume import read,write,validate_result,selected_rows
from navigation_quarantine import validate_quarantine
from navigation_exclusions import Exclusions
from select_navigation_dataset import eligible


def audit(root,records,output,exclusions):
    output.mkdir(parents=True,exist_ok=True);selected=[];case3=[];all_rows=[];provenance=[];issues=set();repos=set();errors=[]
    excluded=Exclusions([read(exclusions)]);global_cases=collections.Counter();quarantined=0
    expected_graph='2c80937e2cb6bef3629498a63b0433c75e009112088eec716b7eec46d0030424'
    for index,record in enumerate(records,1):
        batch=record['batch_id'];receipt=root/'receipts'/(batch+'.json')
        while not receipt.exists():time.sleep(3)
        if read(receipt)!=record:raise ValueError('Restored batch receipt mismatch')
        manifest=record['archive_manifest'];protocol=manifest['protocol'];settings=protocol['input']['config']
        if (settings['model_revision']!='745d2a06103a66d3cfa600aa52fc0d3523010daa' or settings['embedding_max_tokens']!=2048
                or settings['raw_depth']!=8 or settings['max_functions']!=15000 or settings['path_safety_limit']!=0
                or protocol['input']['graph_sha256']!=expected_graph or protocol.get('tf32') is not False):raise ValueError('Unsupported source protocol')
        inventory=read(root/'downloads'/batch/'file_inventory.json');file_hashes={item['path']:item for item in inventory}
        cache={};cutoff=receipt.stat().st_mtime_ns
        # These immutable files were already SHA256-checked by the restore step.
        # Reuse that proof only while size/mtime still precede its completion receipt.
        for name,item in file_hashes.items():
            if '/snapshots/' not in name:continue
            path=root/name;stat=path.stat()
            if stat.st_size==item['bytes'] and stat.st_mtime_ns<=cutoff:
                cache[(str(path.resolve()),stat.st_size,stat.st_mtime_ns)]=item['sha256']
        for repo in manifest['repositories']:
            directory=root/repo['path'];meta=read(directory/'repository.json')
            if str(meta['id'])!=repo['id'] or meta['full_name'].lower()!=repo['name']:raise ValueError('Repository identity differs from manifest')
            if repo['id'] in repos:raise ValueError('Repository repeated in Release batches')
            repos.add(repo['id'])
            if excluded.matches(meta['id'],meta['full_name']):raise ValueError('Benchmark repository in Release data')
            actual=collections.Counter();cases=collections.Counter()
            for issue in selected_rows(read(directory/'collection.json')['rows']):
                identity=(str(issue['repo_id']),int(issue['issue_number']))
                if identity in issues:raise ValueError('Duplicate stable issue across Release batches')
                issues.add(identity);d=directory/'issues'/issue['instance_id']
                valid,reason=validate_result(d,2048,snapshot_cache=cache)
                if not valid:
                    q,detail=validate_quarantine(d,snapshot_cache=cache)
                    if q:actual['quarantined']+=1;quarantined+=1;continue
                    errors.append({'instance_id':issue['instance_id'],'repo':issue['repo'],'reason':reason});continue
                result=read(d/'result.json');actual['evaluated']+=1;cases[result['case']]+=1;global_cases[result['case']]+=1
                actual['canonical']+=int(bool(result.get('canonical')));actual['multihop']+=int(bool(result.get('multihop_eligible')))
                record_meta={key:issue.get(key) for key in ['instance_id','repo','repo_id','issue_number','issue_url','pr_url','base_commit','target']}
                record_meta.update(case=result['case'],target_rank=result.get('target_rank'),source_dir=str(d.resolve()),
                                   release_batch=batch,embedding_device=result.get('embedding_device','legacy_or_unspecified'))
                all_rows.append(record_meta)
                if result['case']=='case3_no_topk_path':case3.append(dict(record_meta,raw_status='ready',origins='server_release_20261222',mode='full_review',prior_review_dir=''))
                path=result.get('canonical')
                if path:
                    graph=read(d/'graph.json');ranks={n:i+1 for i,(n,_) in enumerate(read(d/'ranking.json'))};edges={(e['source'],e['target']) for e in graph['edges']}
                    if not eligible(path,result,ranks,edges):raise ValueError('Native canonical path is not eligible')
                    selected.append(dict(record_meta,hops=path['hops'],path=path['nodes'],function_links=path['function_links'],scope='native_case1_case2'))
            actual['issues']=actual['evaluated']+actual['quarantined']
            if any(actual[key]!=repo['stats'][key] for key in ['issues','evaluated','quarantined','canonical','multihop']) or dict(cases)!=repo['stats']['cases']:
                raise ValueError('Restored repository counts differ from its verified manifest: '+repo['name'])
        provenance.append({'batch_id':batch,'release_url':record['release_url'],'repositories':len(manifest['repositories'])})
        write(output/'audit_progress.json',{'status':'RUNNING','batch_index':index,'total_batches':len(records),'native_selected':len(selected),'case3':len(case3),'errors':errors})
        print('AUDITED',index,len(records),batch,'native',len(selected),'case3',len(case3),flush=True)
    write(output/'validated_server_native.json',{'selected':selected,'errors':errors,'source_batches':provenance})
    write(output/'case3_inventory.json',case3);write(output/'all_issue_inventory.json',all_rows)
    summary={'status':'COMPLETE' if not errors else 'NEEDS_ATTENTION','repositories':len(repos),'raw_unique_issues':len(issues),
             'evaluated_unique':len(all_rows),'quarantined':quarantined,'native_selected':len(selected),'case3':len(case3),
             'cases':dict(global_cases),'errors':errors,'batch_count':len(records),
             'protocol_note':'Same frozen model revision, graph, token budget and hop policy; CPU legacy and CUDA float32 records retain device provenance.'}
    write(output/'audit_summary.json',summary);print(json.dumps(summary),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--manifests',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--exclusions',type=Path,required=True);args=parser.parse_args()
    audit(args.root,read(args.manifests),args.output,args.exclusions)
