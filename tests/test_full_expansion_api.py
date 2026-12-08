import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src/collect"))
from run_full_expansion import GitHub


class FullExpansionAPITests(unittest.TestCase):
    def test_finds_report_after_first_hundred_artifacts(self):
        github = GitHub("head")
        github.api = Mock(side_effect=[
            {"total_count": 101, "artifacts": [{"id": i, "name": f"raw-{i}"} for i in range(100)]},
            {"total_count": 101, "artifacts": [{"id": 100, "name": "master-quality-report"}]}])
        inventory = github.artifacts(123)
        self.assertEqual(len(inventory), 101)
        self.assertEqual(inventory[-1]["name"], "master-quality-report")
        self.assertIn("page=2", github.api.call_args.args[0])

    def test_incomplete_or_duplicate_pagination_is_rejected(self):
        for tail in ([], [{"id": 1}]):
            with self.subTest(tail=tail):
                github = GitHub("head")
                github.api = Mock(side_effect=[{"total_count": 2, "artifacts": [{"id": 1}]},
                                             {"total_count": 2, "artifacts": tail}])
                with self.assertRaisesRegex(ValueError, "pagination"):
                    github.artifacts(123)
