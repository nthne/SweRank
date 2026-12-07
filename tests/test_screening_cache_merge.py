from pathlib import Path
import shutil
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src/collect"))
from navigation_resume import read,write
from merge_screening_caches import merge,verify_monotonic


class ScreeningCacheMergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for n in (0,1):
            p=self.root/"prior"/f"screening-cache-{n}"
            write(p/"screening_config.json",{"shard_index":n})
            write(p/"input_provenance.json",{"session":"frozen","baseline":"digest"})
            row={"instance_id":str(n),"repo_id":n+1,"issue_number":1,"query":"frozen"}
            write(p/f"repos/{n+1}/collection_progress.json",
                  {"rows":[row],"processed_prs":[1],"prs_inspected":1})
            write(p/f"repos/{n+1}/source_cache/source.json",{"text":"immutable"})
        shutil.copytree(self.root/"prior/screening-cache-0",self.root/"current/screening-cache-0")

    def test_scoped_cache_supplements_full_checkpoint(self):
        result=merge(self.root/"current",self.root/"prior",self.root/"merged")
        self.assertEqual(result,[0,1])
        self.assertEqual(read(self.root/"merged/screening-cache-1/repos/2/collection_progress.json")["rows"][0]["query"],"frozen")

    def test_lost_rows_and_source_mutations_fail(self):
        old=self.root/"prior/screening-cache-0";new=self.root/"current/screening-cache-0"
        path=new/"repos/1/collection_progress.json"
        data=read(path);data["rows"]=[];write(path,data)
        with self.assertRaisesRegex(ValueError,"lost or changed"):
            verify_monotonic(new,old)
        write(path,read(old/"repos/1/collection_progress.json"))
        write(new/"repos/1/source_cache/source.json",{"text":"changed"})
        with self.assertRaisesRegex(ValueError,"immutable"):
            verify_monotonic(new,old)


if __name__=="__main__":
    unittest.main()
