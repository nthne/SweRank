import csv
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src/collect"))
from evaluate_screened_pilot import reuse_receipt
from navigation_resume import write
from screening_yield_audit import audit_screening

class ReceiptRecoveryTests(unittest.TestCase):
    def test_unvisited_repo_is_not_verified(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); rd=root/"repos/o__r"
            write(rd/"screening_handoff.json",{"repo_id":"1","schema":"screened-pilot-handoff-v1","input_digest":"x","canonical_instance_ids":[],"cache_artifact":"a"})
            r=reuse_receipt(root,root/"receipt.json")[0]
            self.assertFalse(r["cached_rows_retained"])
            self.assertEqual(r["receipt_state"],"checkpoint_missing")
            self.assertFalse((rd/"collection_progress.json").exists())
            self.assertEqual(r["incremental_raw"],0)
            write(rd/"collection.json",{"rows":[],"report":{"status":"no_single_root_issue"}})
            r=reuse_receipt(root,root/"receipt.json")[0]
            self.assertTrue(r["cached_rows_retained"])
            self.assertEqual(r["checkpoint_source"],"collection.json")

    def test_missing_nonempty_cache_not_claimed_retained(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);rd=root/"repos/o__r"
            write(rd/"screening_handoff.json",{"repo_id":"1","schema":"screened-pilot-handoff-v1","input_digest":"x","canonical_instance_ids":["frozen"],"cache_artifact":"a"})
            r=reuse_receipt(root,root/"receipt.json")[0]
            self.assertEqual(r["confirmed_from_cache"],1)
            self.assertFalse(r["cached_rows_retained"])
            write(rd/"collection_progress.json",{"rows":[]})
            self.assertFalse(reuse_receipt(root,root/"receipt.json")[0]["cached_rows_retained"])

    def test_yield_keeps_zero_yield_and_excludes_unstarted(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with (root/"inventory.csv").open("w",newline="") as f:
                w=csv.writer(f);w.writerow(["repo_id","collection_status","pending"])
                w.writerows([["1","completed_scope",0],["2","completed_scope",0],["3","unstarted",0]])
            rows=[{"repo_id":i,"tier":"D","accepted_unique":0} for i in range(1,4)]
            a=audit_screening(rows,root,{("1",1):{"valid":True,"selection":{"index":{}}}},[rows[2]])
            self.assertEqual(a["by_tier"]["D"]["completed_repos"],2)
            self.assertEqual(a["by_tier"]["D"]["zero_raw_repos"],1)
            self.assertEqual(a["by_tier"]["D"]["selected_per_repo"],.5)
            self.assertIsNone(a["by_tier"]["D"]["descriptive_projection"])
