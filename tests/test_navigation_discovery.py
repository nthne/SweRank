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

    def test_new_pool_excludes_renamed_assigned_ids_and_aliases_without_raw_rows(self):
        write(self.base/"assigned.json", [{"repo_id": "3", "repo": "old/name", "aliases": ["owner/repo4"]}])
        result = discover(self.base/"exclusions.json", self.base/"inventory.csv", self.base/"batch", 1, 1,
                          request=lambda *args: {"total_count": 5, "items": [self.repo(n) for n in range(2, 7)]},
                          pace=0, assigned=self.base/"assigned.json")
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual([r["repo_id"] for r in read(self.base/"batch/candidate_metadata.json")], [5, 6])
        self.assertEqual((self.base/"batch/exclusions.json").read_bytes(), (self.base/"exclusions.json").read_bytes())
        self.assertIn("assigned_repositories_sha256", result)
