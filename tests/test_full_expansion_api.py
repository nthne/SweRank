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

    def test_reviewed_failure_resume_reuses_artifacts_once(self):
        from navigation_resume import write
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); old="b7acc0bd55d7de73dbee0d066bd7029d64a025c8"
            write(root/"summary.json",{"status":"PARTIAL","missing_shards":[],"integrity_errors":0,"benchmark_overlap":0,"selected_unique_issues":414,"backlog_pending":9})
            approval={"run_id":48708089757,"head_sha":old,"preparation_run":48707741422,"baseline_run":48696194565}
            state={**initial_state(),"phase":"EVALUATION","active_run":48708089757,"active_head":old,"preparation_run":48707741422,"baseline_run":48696194565,"reviewed_failure_resume":approval}
            assets=[{"name":f"master-{kind}-{n}","expired":False,"digest":"sha256:test"} for kind in ("shard","index") for n in range(20)]
            gh=SimpleNamespace(head="c"*40,run=Mock(return_value={"path":".github/workflows/master-navigation-v2.yml","head_sha":old,"status":"completed","conclusion":"failure"}),download=Mock(return_value=root),artifacts=Mock(return_value=assets),dispatch=Mock(return_value=123))
            result=advance(state,gh,root)
            self.assertEqual(result["active_run"],123)
            self.assertNotIn("reviewed_failure_resume",result)
            self.assertEqual(gh.dispatch.call_args.kwargs["primary_run"],48708089757)
            self.assertEqual(gh.dispatch.call_args.kwargs["input_run"],48707741422)
            gh.dispatch.reset_mock()
            gh.artifacts.return_value=assets[:-1]
            with self.assertRaisesRegex(ValueError,"lacks all"):
                advance(state,gh,root)
            self.assertFalse(gh.dispatch.called)
            with self.assertRaisesRegex(ValueError,"failed"):
                advance({k:v for k,v in state.items() if k!="reviewed_failure_resume"},gh,root)
