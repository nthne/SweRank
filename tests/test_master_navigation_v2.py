import sys,unittest
from unittest.mock import patch
from urllib.error import HTTPError
from io import BytesIO
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"/"collect"))
from master_navigation_v2 import analyze,simple_paths,manifest_check,decision_rows
from sample_sweloc import api, RateLimitDeferred
class MasterTests(unittest.TestCase):
    def fixture(self,rank=12):
        names=["A","B","T","C","D"]+[f"X{i}" for i in range(20)]
        symbols={n:SimpleNamespace(path="src/a.py",start_line=1,end_line=2,source="def f(): pass") for n in names}
        edges=[{"source":a,"target":b,"type":"call"} for a,b in [("A","B"),("B","T"),("A","C"),("C","D"),("D","T"),("D","A"),("A","X0")]]
        order=["A"]+[n for n in names if n not in ("A","T")];order.insert(rank-1,"T")
        return symbols,edges,[(n,1-i/100) for i,n in enumerate(order)]
    def test_all_paths_and_multihop(self):
        s,e,r=self.fixture();paths=[];a=analyze("T",s,e,r,8,paths.append)
        self.assertEqual(a["case"],"case2_forward");self.assertTrue(a["multihop_eligible"])
        self.assertEqual(a["multihop"]["nodes"],["A","B","T"])
        self.assertIn(["A","C","D","T"],[p["nodes"] for p in paths])
        self.assertIn(["T"],[p["nodes"] for p in paths])
        self.assertTrue(all(len(set(p["nodes"]))==len(p["nodes"]) for p in paths))
    def test_case1_and_top1(self):
        s,e,r=self.fixture(5);a=analyze("T",s,e,r);self.assertEqual(a["case"],"case1_direct");self.assertTrue(a["multihop_eligible"])
        s,e,r=self.fixture(1);a=analyze("T",s,e,r);self.assertFalse(a["multihop_eligible"]);self.assertIsNone(a["canonical"])
    def test_case3(self):
        s,e,r=self.fixture();r=sorted(r,key=lambda x:x[0] in ("A","B","C","D","T"));a=analyze("T",s,e,r)
        self.assertEqual(a["case"],"case3_no_topk_path");self.assertTrue(a["reverse_reachable"]);self.assertIn("retrieval_miss",a["diagnostics"])
        a=analyze("T",s,[],r);self.assertFalse(a["reverse_reachable"]);self.assertIn("no_incoming_full_edge",a["diagnostics"])
    def test_safety_limit(self):
        s,e,r=self.fixture();a=analyze("T",s,e,r,limit=1);self.assertFalse(a["enumeration_complete"]);self.assertFalse(a["multihop_eligible"])
    def test_labels_separate(self):
        s,e,r=self.fixture();a=analyze("T",s,e,r)
        for f,l in decision_rows(a["multihop"],s,e,r):
            self.assertNotIn("target",f);self.assertTrue(all("label" not in c and "teacher_distance" not in c for c in f["candidates"]))
    def test_api_quota_deferred(self):
        h=Message();h["X-RateLimit-Remaining"]="0";h["Retry-After"]="9999"
        e=HTTPError("https://api.github.com/repos/x/y",403,"Forbidden",h,BytesIO(b'{"message":"API rate limit exceeded"}'))
        with patch("sample_sweloc.urlopen",side_effect=e),patch("sample_sweloc.time.sleep"),patch.dict("os.environ",{"SWERANK_API_MAX_WAIT":"2"}):
            with self.assertRaises(RateLimitDeferred):api("/repos/x/y","")
    def test_unknown_403_stops(self):
        e=HTTPError("https://api.github.com/repos/x/y",403,"Forbidden",Message(),BytesIO(b'{"message":"Forbidden"}'))
        with patch("sample_sweloc.urlopen",side_effect=e),patch("sample_sweloc.time.sleep"):
            with self.assertRaises(RateLimitDeferred):api("/repos/x/y","")
    def test_fail_closed(self):
        with self.assertRaises(ValueError):manifest_check({"policy":"fail_closed_repository_level_exclusion","excluded_repos":["x/y"],"sources":[]})
if __name__=="__main__":unittest.main()
