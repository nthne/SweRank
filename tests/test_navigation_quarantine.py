import csv
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src/collect"))
from navigation_fixtures import shard,issue,partial,manifest
from navigation_resume import read,write,merge,candidate_digest,validate_result
from navigation_quarantine import maybe_quarantine,validate_quarantine,raw_location
from navigation_exclusions import Exclusions
from screening_common import MODEL_REVISION
from build_repository_inventory import scan
from publish_navigation_shard import publish
from aggregate_navigation_indexes import aggregate
from prepare_screened_expansion import validate_report
from merge_navigation_indexes import supplement
from navigation_progress import snapshot as progress_snapshot


class QuarantineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)

    def fixture(self,folder="raw",count=15001):
        raw=shard(self.base/folder,0,1)
        config=read(raw/"config.json")
        graph_code=(Path(__file__).resolve().parents[1]/"src/collect/typed_call_graph.py").read_bytes().replace(b"\r\n",b"\n")
        config.update(protocol="typed-v2-full-source-v1",graph_sha256=hashlib.sha256(graph_code).hexdigest(),model_revision=MODEL_REVISION)
        write(raw/"config.json",config)
        row,d=issue(raw);partial(raw,[row]);(d/"result.json").unlink()
        nodes=[{"id":f"function-{i}","path":"src/a.py"} for i in range(count)]
        write(d/"graph.json",{"nodes":nodes,"edges":[]})
        write(d/"error.json",{"instance_id":row["instance_id"],"error":"corpus_too_large"})
        write(d.parent.parent/"collection.json",{**read(d.parent.parent/"collection_progress.json"),"report":{"status":"eligible","issues":1,"stop_reason":"bounded_scope","all_history_complete":False}})
        write(raw/"shard_complete.json",{})
        return raw,row,d

    def test_guard_does_not_quarantine_corpus_at_limit_or_other_error(self):
        raw,row,d=self.fixture(count=15000)
        self.assertIsNone(maybe_quarantine(d))
        self.assertFalse((d/"quarantine.json").exists())
        self.assertFalse(publish(raw,self.base/"selected",self.base/"index","selected"))

    def test_audited_quarantine_is_preserved_raw_and_separate_from_evaluation(self):
        raw,row,d=self.fixture()
        original={n:(d/n).read_bytes() for n in ("issue.json","graph.json","snapshot.json","error.json")}
        receipt=maybe_quarantine(d)
        self.assertEqual((receipt["max_functions"],receipt["source_functions"]),(15000,15001))
        self.assertTrue(validate_quarantine(d)[0]);self.assertFalse(validate_result(d)[0])
        self.assertFalse((d/"result.json").exists())
        for n,payload in original.items():self.assertEqual((d/n).read_bytes(),payload)
        self.assertEqual(maybe_quarantine(d),receipt)
        data=scan(raw)
        self.assertEqual((len(data["failures"]),len(data["errors"])),(0,0))
        progress=progress_snapshot(raw)
        self.assertEqual((progress["accepted_unique"],progress["evaluated_unique"],progress["quarantined_unique"],progress["pending_unique"],progress["errors"]),(1,0,1,0,0))

    def test_pipeline_report_keeps_quarantine_in_raw_but_never_selected(self):
        raw,row,d=self.fixture();maybe_quarantine(d)
        valid_row,_=issue(raw,2)
        state=read(d.parent.parent/"collection.json");state["rows"].append(valid_row);write(d.parent.parent/"collection.json",state)
        self.assertTrue(publish(raw,self.base/"selected",self.base/"indexes/0","selected"))
        result=aggregate(self.base/"indexes",self.base/"report",1)
        self.assertEqual((result["status"],result["raw_unique"],result["evaluated_unique"],result["quarantined_unique"],result["backlog_pending"],result["selected_unique_issues"]),("COMPLETE",2,1,1,0,1))
        self.assertEqual(len(validate_report(self.base/"report")[1]),2)
        with (self.base/"selected/selected_issues.csv").open(encoding="utf8") as stream:
            selected=list(csv.DictReader(stream))
        self.assertEqual([int(r["issue_number"]) for r in selected],[2])
        self.assertEqual(len((self.base/"report/quarantined_issues.jsonl").read_text().splitlines()),1)
        audit=json.loads((self.base/"report/quarantined_issues.jsonl").read_text())
        self.assertEqual(audit["artifact"],"master-shard-0")
        self.assertTrue(audit["receipt_path"].endswith("/quarantine.json"))

    def test_first_report_locator_resolves_to_raw_checkpoint(self):
        record={"artifact":"master-selected-1","run_id":"48279574189","artifact_path":"repos/repo/issues/id"}
        location=raw_location(record)
        self.assertEqual((location["artifact"],location["artifact_run_id"]),("master-shard-1","48279574189"))
        with self.assertRaisesRegex(ValueError,"raw path"):
            raw_location({**record,"artifact_path":"../outside"})

    def test_tampered_evidence_and_receipts_fail_closed(self):
        for what in ("row","graph","snapshot","receipt","result","prior_error"):
            with self.subTest(what=what):
                raw,row,d=self.fixture(what);maybe_quarantine(d)
                if what=="row":
                    value=read(d/"issue.json");value["query"]+=" changed";write(d/"issue.json",value)
                elif what=="graph":
                    value=read(d/"graph.json");value["nodes"][0]["path"]="tests/a.py";write(d/"graph.json",value)
                elif what=="snapshot":
                    snap=read(d/"snapshot.json");(d.parent.parent/"snapshots"/snap["file"]).write_bytes(b"changed")
                elif what=="receipt":
                    q=read(d/"quarantine.json");q["source_functions"]+=1;write(d/"quarantine.json",q)
                elif what=="prior_error":
                    write(d/"error.json",{"error":"changed"})
                else:write(d/"result.json",{})
                self.assertFalse(validate_quarantine(d)[0])
                with self.assertRaisesRegex(ValueError,"invalid quarantine"):maybe_quarantine(d)

    def test_resume_restores_quarantine_and_original_snapshot(self):
        raw,row,d=self.fixture();maybe_quarantine(d)
        source=self.base/"source";shutil.copytree(raw,source/"shard")
        candidates=self.base/"candidates.txt";candidates.write_text("owner/repo\n")
        (source/"input").mkdir();shutil.copy2(candidates,source/"input/candidates.txt")
        (source/"input/model_revision.txt").write_text(MODEL_REVISION)
        config=read(raw/"config.json");config["candidate_digest"]=candidate_digest(candidates)
        events=merge([source],self.base/"restored",config,candidates,Exclusions([manifest()]))
        dest=self.base/"restored/repos/owner__repo/issues"/row["instance_id"]
        self.assertTrue(validate_quarantine(dest)[0]);self.assertFalse(validate_result(dest)[0])
        self.assertIn("restored_quarantine",[e["status"] for e in events])
        self.assertEqual(read(dest/"quarantine.json"),read(d/"quarantine.json"))

    def test_scoped_index_resume_cannot_lose_quarantine_audit(self):
        raw,row,d=self.fixture();maybe_quarantine(d)
        self.assertTrue(publish(raw,self.base/"selected",self.base/"prior/master-index-0","selected"))
        shutil.copytree(self.base/"prior/master-index-0",self.base/"current/master-index-0")
        supplement(self.base/"current",self.base/"prior")
        path=self.base/"current/master-index-0/instances.jsonl"
        records=[json.loads(l) for l in path.read_text().splitlines()]
        records[0]["quarantine"]["source_functions"]+=1
        path.write_text("".join(json.dumps(r)+"\n" for r in records),encoding="utf8")
        index=read(path.parent/"index.json");index["instances_sha256"]=hashlib.sha256(path.read_bytes()).hexdigest();write(path.parent/"index.json",index)
        with self.assertRaisesRegex(ValueError,"quarantine"):supplement(self.base/"current",self.base/"prior")

    def test_collector_quarantines_before_embedding_without_result(self):
        import master_navigation_v2 as collector
        raw,row,d=self.fixture()
        symbols={str(i):SimpleNamespace(id=str(i),path="src/a.py") for i in range(15001)}
        model=None
        with patch.object(collector,"source_snapshot",return_value=self.base),patch.object(collector,"cached_graph",return_value=(symbols,[],{})),patch.object(collector,"encode_cached") as encode:
            self.assertIs(collector.evaluate_issue(row,d.parent.parent,SimpleNamespace(max_functions=15000),model,self.base),model)
            encode.assert_not_called()
        self.assertTrue(validate_quarantine(d)[0]);self.assertFalse((d/"result.json").exists())

    def test_report_rejects_quarantine_as_evaluated_or_selected(self):
        raw,row,d=self.fixture();maybe_quarantine(d)
        self.assertTrue(publish(raw,self.base/"selected",self.base/"indexes/0","selected"))
        aggregate(self.base/"indexes",self.base/"report",1)
        validate_report(self.base/"report")
        p=self.base/"report/summary.json";original=read(p)
        write(p,{**original,"evaluated_unique":1})
        with self.assertRaisesRegex(ValueError,"complete validated"):validate_report(self.base/"report")
        write(p,original)
        records=self.base/"report/unique_issues.jsonl"
        r=json.loads(records.read_text());r["quarantine"]["selected"]=True
        records.write_text(json.dumps(r)+"\n",encoding="utf8")
        with self.assertRaisesRegex(ValueError,"complete validated"):validate_report(self.base/"report")
