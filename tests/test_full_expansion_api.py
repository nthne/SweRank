import sys
import unittest
import json
import tempfile
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src/collect"))
from run_full_expansion import GitHub,advance,initial_state
from expansion_policy import EXHAUST


class FullExpansionAPITests(unittest.TestCase):
    def test_reviewed_controller_handover_requires_exact_active_head(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"pilot_manifest.json").write_text(json.dumps({"execution_policy":EXHAUST,"scope":"screened_expansion","baseline_run":"48018547869"}))
            gh=SimpleNamespace(head="b"*40,run=Mock(return_value={"path":".github/workflows/navigation-expansion-prepare.yml","head_sha":"a"*40,"status":"completed","conclusion":"success"}),download=Mock(return_value=root),dispatch=Mock(return_value=33))
            state={**initial_state(),"phase":"PREPARATION","active_run":22}
            with self.assertRaisesRegex(ValueError,"head mismatch"):advance(state,gh,root)
            self.assertFalse(gh.dispatch.called)
            result=advance({**state,"active_head":"a"*40},gh,root)
            self.assertEqual((result["phase"],result["active_run"],result["active_head"]),("EVALUATION",33,"b"*40))
            self.assertEqual(gh.dispatch.call_args.args,("master-navigation-v2.yml",))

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
