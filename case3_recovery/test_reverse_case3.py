import unittest, tempfile, pathlib, json, tarfile, io, hashlib, sqlite3
from types import SimpleNamespace
from unittest.mock import patch
import reverse_case3 as m

class Tests(unittest.TestCase):
    def test_paths(self):
        inc={'T':{'E'},'E':{'D'},'D':{'C','A'},'C':{'B'},'B':{'A'},'A':{'C'}}
        ps=list(m.paths('T',inc,5))
        self.assertIn(('A','B','C','D','E','T'),ps)
        self.assertIn(('C','D','E','T'),ps)
        self.assertTrue(all(len(p)==len(set(p)) and len(p)<=6 for p in ps))
    def test_pruning(self):
        c={'id':'x','nodes':['A','B','C','T']}; es={('A','B'),('B','C'),('C','T')}; ns={n:{'source_quality':'verified_base_snapshot'} for n in c['nodes']}
        r={'id':'x','status':'accept','score':90,'start_index':1,'target_supported':'yes','reason':'test evidence','edge_evidence':['edge1','edge2']}
        self.assertEqual(m.validate_review(r,c,es,ns,2)['selected_nodes'],['B','C','T'])
        with self.assertRaises(ValueError):m.validate_review(dict(r,start_index=2),c,es,ns,2)
        with self.assertRaises(ValueError):m.validate_review(r,c,{('B','C')},ns,2)
        self.assertEqual(m.validate_review(r,c,es,{n:{'source_quality':'graph_excerpt_unverified'} for n in ns},2)['status'],'uncertain')
    def test_mock_full_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); repo=root/'raw'/'r'; d=repo/'issues'/'i'; d.mkdir(parents=True); (repo/'snapshots').mkdir(); path=repo/'snapshots'/'sha.tar.gz'
            code='\n'.join('def '+n+'(): pass' for n in 'ABCDET')+'\n'
            with tarfile.open(path,'w:gz') as t:
                b=code.encode(); info=tarfile.TarInfo('a.py'); info.size=len(b);t.addfile(info,io.BytesIO(b))
            m.dump(d/'snapshot.json',{'file':path.name,'commit':'sha','sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
            issue={'instance_id':'i','target':'T','base_commit':'sha','repo':'a/b','query':'A calls T'};m.dump(d/'issue.json',issue)
            rank=[[f'X{i}',0.5] for i in range(10)]+[[n,0.1] for n in 'ABCDET']; m.dump(d/'ranking.json',rank)
            m.dump(d/'result.json',dict(issue,case='case3_no_topk_path',target_rank=16))
            edges=[{'source':u,'target':v,'type':'call'} for u,v in zip('ABCDE','BCDET')];m.dump(d/'graph.json',{'nodes':[{'id':n,'path':'a.py','start_line':i+1,'end_line':i+1,'source':''} for i,n in enumerate('ABCDET')]+[{'id':f'X{i}','path':'a.py','start_line':1,'end_line':1} for i in range(10)],'edges':edges})
            args=SimpleNamespace(output=root/'out',min_hops=2,max_paths=0,prepare_only=True,batch=4,max_chars=100000);db=sqlite3.connect(':memory:')
            r=m.process(d,args,db);self.assertEqual(r['raw_path_count'],5);self.assertEqual(r['best_ancestor_rank_5'],11);self.assertEqual(r['best_ancestor_rank_4'],12)
            args.prepare_only=False
            def mock(prompt,payload,*_):
                if 'candidates' in payload:
                    return {'reviews':[{'id':c['id'],'status':'accept','score':90,'start_index':len(c['nodes'])-3,'target_supported':'yes','reason':'mock only','edge_evidence':['mock','mock']} for c in payload['candidates']]}
                return {'selected_id':payload['paths'][0]['id'],'reason':'mock only'}
            with patch.object(m,'api',mock):r=m.process(d,args,db)
            self.assertEqual(r['status'],'accepted_auxiliary');self.assertEqual(r['selected']['nodes'],['D','E','T']);self.assertEqual(r['selected']['hops'],2);db.close()
if __name__=='__main__':unittest.main()
