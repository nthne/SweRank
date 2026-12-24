import csv
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import hashlib
import base64

import gateway
import inventory_case3
import reverse_case3
from remote_zip import RangeReader
import fetch_case3_sources
import sync_case3_artifacts
import zipfile
import finish_review
from datetime import datetime,timezone


class GatewayTests(unittest.TestCase):
    def test_retry_after_numeric_and_http_date(self):
        self.assertEqual(gateway.retry_delay({'Retry-After':'2.5'},15),2.5)
        now=datetime(2031,1,1,tzinfo=timezone.utc)
        self.assertEqual(gateway.retry_delay({'Retry-After':'Wed, 01 Jan 2031 00:02:00 GMT'},15,now),120)
        self.assertEqual(gateway.retry_delay({},15),15)

    def test_long_provider_cooldown_pauses_without_immediate_retries(self):
        calls=[]
        class Opener:
            def open(self,request,**kwargs):
                calls.append(1)
                raise urllib.error.HTTPError(request.full_url,429,'limited',{'Retry-After':'120'},io.BytesIO(b'{}'))
        with patch.dict(os.environ,{'CF_AIG_TOKEN':'fake'},clear=True),patch('gateway.urllib.request.build_opener',return_value=Opener()),patch('gateway.time.sleep') as sleep:
            args=self.args();gateway.configure(args)
            with self.assertRaises(gateway.RateLimitError) as caught:gateway.complete('p',{},args)
        self.assertEqual(caught.exception.retry_after,120)
        self.assertEqual(len(calls),1);sleep.assert_not_called()

    def setUp(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        self.env_file=Path(directory.name)/'.env'
        patcher=patch('gateway.ENV_FILE',self.env_file);patcher.start();self.addCleanup(patcher.stop)

    def args(self, **kwargs):
        return SimpleNamespace(provider='cloudflare',base_url=None,model=None,prepare_only=False,**kwargs)

    def test_dotenv_credentials_without_interpolation_and_shell_precedence(self):
        self.env_file.write_text("CF_AIG_TOKEN='fake-${LITERAL}'\nCLOUDFLARE_ACCOUNT_ID=dotenv-account\nLLM_MODEL=dotenv-model\n",encoding='utf-8-sig')
        with patch.dict(os.environ,{},clear=True):
            args=self.args();gateway.configure(args)
            self.assertEqual(os.environ['CF_AIG_TOKEN'],'fake-${LITERAL}')
            self.assertEqual(args.model,'dotenv-model')
            self.assertIn('/dotenv-account/gemini/compat',args.base_url)
        with patch.dict(os.environ,{'CF_AIG_TOKEN':'shell-fake','LLM_MODEL':'shell-model'},clear=True):
            args=self.args();gateway.configure(args)
            self.assertEqual(os.environ['CF_AIG_TOKEN'],'shell-fake')
            self.assertEqual(args.model,'shell-model')
            args=self.args();args.model='cli-model';gateway.configure(args)
            self.assertEqual(args.model,'cli-model')

    def test_stored_key_request_and_cache(self):
        args=self.args();db=sqlite3.connect(':memory:')
        db.execute('create table cache(id text primary key,response text)')
        response={'choices':[{'message':{'content':'```json\n{"reviews": []}\n```'}}]}
        seen=[]
        class Opener:
            def open(self,request,**kwargs):
                seen.append(request);return io.BytesIO(json.dumps(response).encode())
        with patch.dict(os.environ,{'CF_AIG_TOKEN':'fake-test-secret'},clear=True),patch('gateway.urllib.request.build_opener',return_value=Opener()):
            gateway.configure(args)
            first=reverse_case3.api('prompt',{'issue':'fixture'},args,db)
            self.assertEqual(first,{'reviews':[]})
            self.assertEqual(reverse_case3.api('prompt',{'issue':'fixture'},args,db),first)
        self.assertEqual(len(seen),1)
        self.assertEqual(seen[0].get_header('Cf-aig-authorization'),'Bearer fake-test-secret')
        self.assertIsNone(seen[0].get_header('Authorization'))
        self.assertEqual(seen[0].get_header('User-agent'),'SweRank-Case3-Recovery/2.0')
        self.assertEqual(json.loads(seen[0].data)['model'],gateway.MODEL)
        self.assertNotIn('fake-test-secret',str(db.execute('select * from cache').fetchall()))
        db.close()

    def test_no_credentials_for_preparation_and_block_wrong_gateway(self):
        args=self.args();args.prepare_only=True
        with patch.dict(os.environ,{},clear=True):
            gateway.configure(args)
            args.prepare_only=False
            with self.assertRaises(ValueError):gateway.configure(args)
            args.prepare_only=True;args.base_url='https://example.com/compat'
            with self.assertRaises(ValueError):gateway.configure(args)

    def test_auth_error_does_not_retry(self):
        args=self.args();calls=[]
        class Opener:
            def open(self,request,**kwargs):
                calls.append(1)
                raise urllib.error.HTTPError(request.full_url,403,'forbidden',{},None)
        with patch.dict(os.environ,{'CF_AIG_TOKEN':'fake'},clear=True),patch('gateway.urllib.request.build_opener',return_value=Opener()):
            gateway.configure(args)
            with self.assertRaises(gateway.AuthorizationError):gateway.complete('p',{},args)
        self.assertEqual(len(calls),1)

    def test_gemini_review_array_envelope(self):
        response={'choices':[{'message':{'content':'[{"id":"fixture","status":"uncertain"}]'}}]}
        class Opener:
            def open(self,request,**kwargs):return io.BytesIO(json.dumps(response).encode())
        with patch.dict(os.environ,{'CF_AIG_TOKEN':'fake'},clear=True),patch('gateway.urllib.request.build_opener',return_value=Opener()):
            args=self.args();gateway.configure(args)
            answer=gateway.complete('p',{'candidates':[{'id':'fixture'}]},args)
        self.assertEqual(answer,{'reviews':[{'id':'fixture','status':'uncertain'}]})


class InventoryTests(unittest.TestCase):
    def test_lower_minimum_reschedules_stricter_completed_checkpoints(self):
        for status in ['no_path_at_min_hops','accepted_auxiliary','no_accepted_path']:
            row={'status':status,'min_hops':2,'review_policy':reverse_case3.REVIEW_POLICY}
            self.assertTrue(finish_review.needs_retry({},row,1))
            self.assertFalse(finish_review.needs_retry({},row,2))
        self.assertFalse(finish_review.needs_retry({},{'status':'no_incoming_path','min_hops':2},1))
        self.assertTrue(finish_review.needs_retry({},{'status':'accepted_auxiliary','min_hops':1},1))
        self.assertFalse(finish_review.needs_retry({},{'status':'accepted_auxiliary','min_hops':1,'review_policy':reverse_case3.REVIEW_POLICY},1))
        self.assertTrue(finish_review.needs_retry({},{'status':'accepted_auxiliary','min_hops':1},2))

    def test_final_report_joins_all_issue_checkpoints_and_verifies_selected_edges(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);output=root/'review';manifest=root/'manifest.csv'
            with manifest.open('w',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=['instance_id']);writer.writeheader()
                writer.writerows([{'instance_id':'one'},{'instance_id':'two'}])
            selected={'nodes':['A','B','T'],'hops':2,'score':90,'reason':'fixture','edge_evidence':['ab','bt']}
            reverse_case3.dump(output/'issues/one.json',{'instance_id':'one','repo':'a/b','target':'T','status':'accepted_auxiliary','selected':selected,'min_hops':2,'review_policy':reverse_case3.REVIEW_POLICY})
            reverse_case3.dump(output/'issues/two.json',{'instance_id':'two','repo':'a/b','status':'no_incoming_path'})
            reverse_case3.dump(root/'prepared/one/issue_context.json',{'nodes':[{'id':node,'source_quality':'verified_base_commit_blob'} for node in ['A','B','T']],
                                'edges':[{'source':'A','target':'B'},{'source':'B','target':'T'}]})
            command=['finish_review.py','--manifest',str(manifest),'--input',str(root/'raw'),'--output',str(output),'--min-hops','2']
            with patch('sys.argv',command),patch('builtins.print'):finish_review.main()
            receipt=reverse_case3.read(output/'run_finished.json')
            self.assertEqual(receipt['status'],'COMPLETE')
            self.assertEqual(receipt['reported_issues'],2)
            self.assertEqual(receipt['selected_paths_verified'],1)
            self.assertEqual(reverse_case3.read(output/'summary.json')['total_case3'],2)

    def test_invalid_short_suffix_is_repaired_and_validated_before_caching(self):
        candidate={'id':'path','nodes':['A','B','C','T']}
        edges={('A','B'),('B','C'),('C','T')}
        nodes={node:{'source_quality':'verified_base_commit_blob'} for node in candidate['nodes']}
        invalid={'id':'path','status':'accept','score':90,'start_index':2,'reason':'evidence','target_supported':'yes','description_sufficient':'yes','issue_relevance':'yes','edge_evidence':['ct']}
        valid=dict(invalid,start_index=1,edge_evidence=['bc','ct'])
        args=SimpleNamespace(min_hops=2,provider='cloudflare',base_url='https://example.test',model='fixture')
        payload={'candidates':[candidate]};db=sqlite3.connect(':memory:');db.execute('create table cache(id text primary key,response text)')
        with patch('reverse_case3.api',side_effect=[{'reviews':[invalid]},{'reviews':[valid]}]) as api:
            result=reverse_case3.review_batch([candidate],payload,edges,nodes,args,db)
        self.assertEqual(api.call_count,2)
        self.assertEqual(result[0]['selected_nodes'],['B','C','T'])
        self.assertEqual(reverse_case3.api(reverse_case3.PROMPT,payload,args,db),{'reviews':[valid]})
        db.close()

    def test_final_comparison_keeps_shared_source_once(self):
        group=[{'id':'one','nodes':['A','B','T'],'edge_evidence':['ab','bt'],'reason':'one'},
               {'id':'two','nodes':['C','B','T'],'edge_evidence':['cb','bt'],'reason':'two'}]
        packet=reverse_case3.final_packet('issue','T',group,lambda node:{'id':node,'source':'full '+node})
        self.assertEqual([n['id'] for n in packet['nodes']],['A','B','C','T'])
        self.assertEqual(packet['paths'][1]['nodes'],['C','B','T'])
        self.assertEqual(packet['paths'][0]['edge_evidence'],['ab','bt'])

    def test_concurrent_issues_share_cache_without_sharing_connections(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);output=root/'review';output.mkdir()
            db=sqlite3.connect(output/'llm_cache.sqlite');db.execute('pragma journal_mode=WAL')
            db.execute('create table cache(id text primary key,response text)');db.commit();db.close()
            jobs=[]
            for index in range(6):
                path=root/'raw'/str(index)/'result.json'
                reverse_case3.dump(path,{'instance_id':str(index)});jobs.append(path)
            args=SimpleNamespace(output=output,workers=3)
            def process(directory,args,connection):
                iid=directory.name
                connection.execute('insert into cache values(?,?)',(iid,'{}'));connection.commit()
                return {'instance_id':iid,'status':'prepared'}
            with patch('reverse_case3.process',side_effect=process):
                rows=list(reverse_case3.review_jobs(jobs,args))
            self.assertEqual({r['instance_id'] for r in rows},{str(i) for i in range(6)})
            db=sqlite3.connect(output/'llm_cache.sqlite')
            try:self.assertEqual(db.execute('select count(*) from cache').fetchone()[0],6)
            finally:db.close()
            self.assertEqual(len(list((output/'issues').glob('*.json'))),6)

    def test_atomic_report_retries_windows_file_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination=Path(temporary)/'report.json';original=Path.replace;calls=[]
            def replace(path,target):
                calls.append(1)
                if len(calls)<3:raise PermissionError('temporary Windows file lock')
                return original(path,target)
            with patch('pathlib.Path.replace',replace),patch('reverse_case3.time.sleep'):
                reverse_case3.dump(destination,{'done':True})
            self.assertEqual(json.loads(destination.read_text()),{'done':True})
            self.assertEqual(len(calls),3)

    def test_union_retains_missing_and_conflicts_without_double_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);manifest=root/'branch.csv'
            with manifest.open('w',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=['instance_id','repo','issue_number','base_commit','target','target_rank'])
                writer.writeheader();writer.writerow(dict(instance_id='a',repo='a/b',issue_number=1,base_commit='sha',target='T',target_rank=20))
            for copy,rank in [('one',20),('two',20)]:
                directory=root/'raw'/copy/'issues'/'a'
                reverse_case3.dump(directory/'result.json',dict(instance_id='a',repo='a/b',issue_number=1,base_commit='sha',target='T',target_rank=rank,case=inventory_case3.CASE))
            rows,summary=inventory_case3.inventory(manifest,[root/'raw'],root/'out')
            self.assertEqual(summary['union_case3'],1)
            self.assertEqual(summary['local_raw_case3_copies'],2)
            self.assertEqual(rows[0]['raw_status'],'missing_or_incompatible_raw')


class RangeTests(unittest.TestCase):
    def test_seek_and_blocks(self):
        data=b'0123456789abcdefghijklmnop';requests=[]
        class Response(io.BytesIO):pass
        def urlopen(request,**kwargs):
            value=request.get_header('Range');requests.append(value)
            start,end=map(int,value.removeprefix('bytes=').split('-'))
            response=Response(data[start:end+1]);response.status=206
            response.headers={'Content-Range':f'bytes {start}-{end}/{len(data)}'}
            self.assertIsNone(request.get_header('Authorization'))
            return response
        with patch('remote_zip.urllib.request.urlopen',side_effect=urlopen):
            reader=RangeReader('https://storage.example/fixture',block_size=8)
            reader.seek(-6,2);self.assertEqual(reader.read(),data[-6:])
            reader.seek(5);self.assertEqual(reader.read(12),data[5:17])
            count=len(requests);reader.seek(6);self.assertEqual(reader.read(2),data[6:8]);self.assertEqual(len(requests),count)


class SourceTests(unittest.TestCase):
    def test_full_base_blob_is_verified_and_tampering_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);directory=root/'repos'/'a__b'/'issues'/'issue';directory.mkdir(parents=True)
            data=b'def target():\n    return 42\n';blob=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
            record={'type':'file','encoding':'base64','content':base64.b64encode(data).decode(),'sha':blob}
            destination=directory.parent.parent/'base_sources'/'commit'/'a.py'
            with patch('fetch_case3_sources.urllib.request.urlopen',return_value=io.BytesIO(json.dumps(record).encode())):
                self.assertEqual(fetch_case3_sources.fetch_file((destination,'a/b','commit','a.py'),'test'),'downloaded')
            issue={'repo':'a/b','base_commit':'commit'}
            nodes={'T':{'id':'T','path':'a.py','start_line':1,'end_line':2,'source':'truncated'}}
            get,archive=reverse_case3.source_reader(directory,issue,nodes)
            self.assertIsNone(archive)
            self.assertEqual(get('T')['source_quality'],'verified_base_commit_blob')
            self.assertIn('return 42',get('T')['source'])
            destination.write_bytes(b'tampered')
            get,_=reverse_case3.source_reader(directory,issue,nodes)
            with self.assertRaises(ValueError):get('T')


class SyncTests(unittest.TestCase):
    def test_retry_artifact_must_match_frozen_rank_and_only_required_files_are_kept(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);payloads={}
            for artifact_id,rank in [(2,21),(1,20)]:
                stream=io.BytesIO()
                with zipfile.ZipFile(stream,'w') as archive:
                    directory='repos/a__b/issues/i/'
                    result=dict(instance_id='i',base_commit='sha',target='T',target_rank=rank,case='case3_no_topk_path')
                    for name,data in [('result.json',result),('issue.json',{}),('graph.json',{}),('ranking.json',[]),('snapshot.json',dict(file='sha.tar.gz',sha256='unused'))]:
                        archive.writestr(directory+name,json.dumps(data))
                    archive.writestr('unrelated-large-file.bin',b'not needed')
                payloads[artifact_id]=stream.getvalue()
            artifacts=[dict(id=i,digest='sha256:unused') for i in [2,1]]
            rows=[dict(instance_id='i',base_commit='sha',target='T',target_rank=20)]
            with patch('sync_case3_artifacts.download_url',side_effect=lambda repo,artifact_id:artifact_id),patch('sync_case3_artifacts.RangeReader',side_effect=lambda artifact_id:io.BytesIO(payloads[artifact_id])):
                result=sync_case3_artifacts.download_group([], 'a/b', root, ('123','master-shard-0'),rows,artifacts)
            self.assertEqual(result['artifact_id'],1)
            self.assertTrue((root/'123/master-shard-0/repos/a__b/issues/i/graph.json').is_file())
            self.assertFalse(list(root.rglob('unrelated-large-file.bin')))


if __name__=='__main__':unittest.main()
