import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src/collect"))
from navigation_fixtures import manifest
from navigation_resume import read,write
from prepare_navigation_expansion import prepare


class ExpansionFreezeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        write(self.base/"exclusions.json",manifest())
        self.discovery=self.base/"discovery";self.discovery.mkdir()
        self.baseline=self.base/"baseline"
        write(self.baseline/"summary.json",{"backlog_pending":0,"missing_shards":[],"integrity_errors":0,
              "selected_unique_issues":2,"retrieval_protocol":{"model_revision":"revision"}})
        (self.baseline/"unique_issues.jsonl").write_text("{}\n")
        self.candidates=self.discovery/"candidate_repositories_1.txt";self.candidates.write_bytes(b"owner/repo\n")
        write(self.discovery/"discovery_metadata.json",{"status":"COMPLETE","candidate_count":1,"requested":1,
              "sha256":{self.candidates.name:hashlib.sha256(self.candidates.read_bytes()).hexdigest()},
              "exclusions_sha256":hashlib.sha256((self.base/"exclusions.json").read_bytes()).hexdigest()})
        (self.base/"revision.txt").write_text("revision\n")

    def freeze(self):
        return prepare(self.discovery,self.baseline,self.base/"exclusions.json",self.base/"revision.txt",self.base/"frozen","expansion-001")

    def test_freezes_separate_cap_ten_protocol(self):
        self.freeze()
        self.assertEqual(read(self.base/"frozen/batch.json")["max_issues_per_repo"],10)
        self.assertEqual((self.base/"frozen/candidates.txt").read_bytes(),self.candidates.read_bytes())
        with self.assertRaisesRegex(ValueError,"must not exist"):self.freeze()

    def test_unresolved_backlog_blocks_freeze(self):
        r=read(self.baseline/"summary.json");r["backlog_pending"]=1;write(self.baseline/"summary.json",r)
        with self.assertRaisesRegex(ValueError,"backlog"):self.freeze()
        self.assertFalse((self.base/"frozen").exists())

    def test_changed_candidate_checksum_blocks_freeze(self):
        self.candidates.write_text("other/repo\n")
        with self.assertRaisesRegex(ValueError,"checksum"):self.freeze()
        self.assertFalse((self.base/"frozen").exists())
