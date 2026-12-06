import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/collect"))
from navigation_resume import read, write
from build_repository_inventory import build_inventory, scan
from navigation_fixtures import shard, issue, partial


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name); self.raw = shard(self.base / "raw")

    def test_union_partial_audit_orphans_and_invalid_results(self):
        row, d = issue(self.raw)
        other, od = issue(self.raw, 2)
        partial(self.raw, [row])
        (od / "paths.jsonl.gz").write_bytes(b"corrupt")
        audit, ad = issue(self.raw, 3)
        (ad / "result.json").unlink()
        (self.raw / "repos/owner__repo/pr_audit.jsonl").write_text(json.dumps({"pr_number": 3, "rows": [audit]}) + "\n")
        result = build_inventory(self.raw, self.base / "inventory")
        self.assertEqual((result["raw_unique"], result["evaluated_unique"], result["pending_unique"]), (3, 1, 2))
        self.assertEqual(len((self.base / "inventory/pending_issues.jsonl").read_text().splitlines()), 2)
        self.assertEqual((self.base / "inventory/partial_repositories.txt").read_text().strip(), "owner/repo")

    def test_global_canonical_does_not_fall_back_to_later_pr(self):
        row, d = issue(self.raw, 1, "later", "2022-01-01")
        other = shard(self.raw / "other", 1, 2)
        early, ed = issue(other, 1, "earlier", "2020-01-01")
        (ed / "result.json").unlink()
        rec = scan(self.raw)["records"][0]
        self.assertEqual(rec["row"]["instance_id"], "earlier")
        self.assertFalse(rec["valid"])

    def test_benchmark_id_and_completed_empty_repo(self):
        issue(self.raw, repo_id=999)
        result = build_inventory(self.raw, self.base / "inventory")
        self.assertEqual(result["raw_unique"], 0)
        self.assertEqual(len(result["benchmark_exclusions"]), 1)
        rd = self.raw / "repos/empty"
        write(rd / "repository.json", {"id": 2, "full_name": "empty/repo"})
        write(rd / "collection.json", {"rows": [], "report": {"status": "no_single_root_issue", "prs_inspected": 12}})
        result = build_inventory(self.raw, self.base / "inventory2")
        self.assertEqual((self.base / "inventory2/no_eligible_repositories.txt").read_text().strip(), "empty/repo")

    def test_protocol_mismatch_rejected(self):
        second = shard(self.raw / "other")
        config = read(second / "config.json"); config["model_revision"] = "other"
        write(second / "config.json", config)
        with self.assertRaisesRegex(ValueError, "incompatible"):scan(self.raw)

    def test_stale_complete_collection_cannot_hide_newer_partial_rows(self):
        one,_=issue(self.raw);two,d=issue(self.raw,2);(d/"result.json").unlink()
        partial(self.raw,[one,two])
        write(self.raw/"repos/owner__repo/collection.json",{"rows":[one],"report":{"status":"eligible","prs_inspected":1}})
        build_inventory(self.raw,self.base/"inventory")
        self.assertEqual((self.base/"inventory/partial_repositories.txt").read_text().strip(),"owner/repo")
