import csv
import tempfile
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/collect"))
from navigation_fixtures import manifest
from navigation_resume import read, write
from discover_navigation_batch import discover


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        write(self.base / "exclusions.json", manifest())
        (self.base / "inventory.csv").write_text("repo_id,repo,collection_status\n2,old/repo,partial\n")

    def repo(self, rid):
        return {"id": rid, "full_name": f"owner/repo{rid}", "html_url": f"https://github.com/owner/repo{rid}",
                "stargazers_count": 1000, "size": 100, "language": "Python", "has_issues": True}

    def test_partitions_before_pagination_and_excludes_stable_ids(self):
        queries = []
        def request(url, token):
            query = parse_qs(urlparse(url).query)["q"][0]; queries.append(query)
            if len(queries) == 1:return {"total_count": 1001, "items": []}
            return {"total_count": 5, "items": [self.repo(r) for r in (999, 2, 3, 4, 5)]}
        result = discover(self.base / "exclusions.json", self.base / "inventory.csv", self.base / "batch", 2, 1, request=request, pace=0)
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["reserve_count"], 1)
        self.assertNotEqual(queries[0], queries[1])
        self.assertEqual((self.base / "batch/candidate_repositories_2.txt").read_text().splitlines(), ["owner/repo3", "owner/repo4"])
        with self.assertRaisesRegex(ValueError, "overwrite"):
            discover(self.base / "exclusions.json", self.base / "inventory.csv", self.base / "batch")

    def test_incomplete_response_preserves_partial_audit(self):
        result = discover(self.base / "exclusions.json", self.base / "inventory.csv", self.base / "batch", 2, 0,
                          request=lambda *args: {"total_count": 5, "items": [], "incomplete_results": True}, pace=0)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["candidate_count"], 0)
        self.assertTrue(result["error"])

    def test_unresolved_exclusions_fail_closed(self):
        m = manifest(); m.pop("identities_resolved"); write(self.base / "exclusions.json", m)
        with self.assertRaisesRegex(ValueError, "resolve"):
            discover(self.base / "exclusions.json", self.base / "inventory.csv", self.base / "batch")
