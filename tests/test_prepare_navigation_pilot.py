import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src/collect"))
from navigation_fixtures import manifest
from navigation_resume import read,write
from prepare_navigation_pilot import prepare


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.frozen=self.base/"frozen";self.frozen.mkdir()
        names=[f"owner/repo{n}" for n in range(30)]
        payload="".join(n+"\n" for n in names).encode()
        (self.frozen/"candidates.txt").write_bytes(payload)
        (self.frozen/"model_revision.txt").write_text("pinned")
        write(self.frozen/"exclusions.json",manifest())
        checksum=hashlib.sha256(payload).hexdigest()
        write(self.frozen/"batch.json",{"batch_id":"expansion-001","candidate_file_sha256":checksum,"max_issues_per_repo":10})
        write(self.base/"pilot.json",{"parent_input_run":123,"parent_candidate_sha256":checksum,"batch_id":"expansion-pilot-001",
              "repositories":[{"repo":n,"repo_id":i+1} for i,n in enumerate(names[:20])]})

    def test_freezes_twenty_without_changing_parent(self):
        before=(self.frozen/"candidates.txt").read_bytes()
        prepare(self.frozen,self.base/"pilot.json",self.base/"pilot",123)
        self.assertEqual(read(self.base/"pilot/batch.json")["candidate_count"],20)
        self.assertEqual((self.frozen/"candidates.txt").read_bytes(),before)

    def test_parent_checksum_is_required(self):
        plan=read(self.base/"pilot.json");plan["parent_candidate_sha256"]="wrong";write(self.base/"pilot.json",plan)
        with self.assertRaisesRegex(ValueError,"checksum"):prepare(self.frozen,self.base/"pilot.json",self.base/"pilot",123)
        self.assertFalse((self.base/"pilot").exists())

    def test_cannot_add_unverified_repo(self):
        plan=read(self.base/"pilot.json");plan["repositories"][0]["repo"]="outside/repo";write(self.base/"pilot.json",plan)
        with self.assertRaisesRegex(ValueError,"outside frozen"):prepare(self.frozen,self.base/"pilot.json",self.base/"pilot",123)
