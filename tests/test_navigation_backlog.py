import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/collect"))
from navigation_resume import read, write
from master_navigation_v2 import run_backlog, repo_collect
from navigation_fixtures import shard, issue, partial


class BacklogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.raw = shard(Path(self.tmp.name) / "raw")
        self.args = SimpleNamespace(**read(self.raw / "config.json"), max_new_issues=0)

    def test_partial_saved_rows_only_and_valid_result_is_untouched(self):
        row, d = issue(self.raw); pending, pd = issue(self.raw, 2)
        saved = (pd / "result.json").read_bytes(); (pd / "result.json").unlink()
        partial(self.raw, [row, pending])
        frozen = {str(p):p.read_bytes() for p in d.iterdir()}
        collection = (d.parent.parent / "collection_progress.json").read_bytes()
        def evaluate(row, rd, args, model, tmp):
            self.assertEqual(row, pending)
            (pd / "result.json").write_bytes(saved)
            return model
        with patch("master_navigation_v2.repo_collect", side_effect=AssertionError("must not crawl")):
            result = run_backlog(self.raw, self.args, evaluator=evaluate)
        self.assertEqual(result["status"], "BACKLOG_COMPLETE")
        self.assertEqual(result["backlog_completed"], 1)
        self.assertEqual(frozen, {str(p):p.read_bytes() for p in d.iterdir()})
        self.assertEqual(collection, (d.parent.parent / "collection_progress.json").read_bytes())
        self.assertFalse((self.raw / "shard_complete.json").exists())
        self.assertFalse((d.parent.parent / "complete.json").exists())

    def test_failure_is_retryable_and_not_complete(self):
        row, d = issue(self.raw); (d / "result.json").unlink(); partial(self.raw, [row])
        result = run_backlog(self.raw, self.args, evaluator=Mock(side_effect=ValueError("SHA unavailable")))
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(result["backlog_remaining"], 1)
        self.assertTrue(read(d / "error.json")["retryable"])

    def test_bounded_attempt_keeps_pending(self):
        saved = {}
        rows = []
        for n in (1, 2):
            row, d = issue(self.raw, n); rows.append(row)
            saved[n] = (d / "result.json").read_bytes(); (d / "result.json").unlink()
        partial(self.raw, rows); self.args.max_new_issues = 1
        def evaluate(row, rd, *args):
            (rd / "issues" / row["instance_id"] / "result.json").write_bytes(saved[row["issue_number"]])
        result = run_backlog(self.raw, self.args, evaluator=evaluate)
        self.assertEqual((result["status"], result["backlog_remaining"]), ("PARTIAL", 1))
        result = run_backlog(self.raw, self.args, evaluator=evaluate)
        self.assertEqual((result["backlog_initial"],result["backlog_completed"],result["status"]),(2,2,"BACKLOG_COMPLETE"))

    def test_quota_counts_unique_issues_and_stops_within_one_pr(self):
        rd = self.raw / "repos/owner__repo"
        existing, _ = issue(self.raw)
        partial(self.raw, [existing, {**existing, "instance_id": "duplicate", "pr_number": 9}])
        a = self.args; a.max_issues_per_repo = 2
        meta = {"id": 1, "full_name": "owner/repo", "language": "Python", "has_issues": True, "stargazers_count": 100}
        pr = {"number": 10, "merged_at": "2020", "base": {"sha": "abc"}, "head": {"sha": "def"}, "html_url": "pr"}
        def request(url, token):
            if url == "/repos/owner/repo":return meta
            if "/pulls/10" in url:return {"changed_files": 0}
            return {"state": "closed", "title": "bug", "html_url": "issue"}
        with patch.dict(os.environ, {"GITHUB_TOKEN": "test"}), patch("master_navigation_v2.api", side_effect=request), patch("master_navigation_v2.fixing_issues", return_value=[2, 3]), patch("master_navigation_v2.single_root", return_value=("T", "")), patch("master_navigation_v2.stream_pages", side_effect=[[pr], []]):
            rows, report = repo_collect("owner/repo", a, set(), rd)
        self.assertEqual({r["issue_number"] for r in rows}, {1, 2})
        self.assertEqual(report["issues"], 2)
        self.assertEqual(report["stop_reason"], "quota_reached")

    def test_changed_pending_query_is_rejected_before_evaluation(self):
        row,d=issue(self.raw);(d/"result.json").unlink();partial(self.raw,[row])
        frozen=[{"identity":["1",1],"row":{**row,"query":"changed query"}}]
        evaluator=Mock()
        with self.assertRaisesRegex(ValueError,"frozen input"):
            run_backlog(self.raw,self.args,frozen,evaluator)
        evaluator.assert_not_called()

    def test_partial_embedding_batches_are_reused_after_failure(self):
        import numpy as np
        from master_navigation_v2 import encode_cached
        model=SimpleNamespace(max_seq_length=2048,prompts={})
        texts=[f"source {n}" for n in range(20)]
        calls=[]
        def fail_second(model,texts,prompt=None):
            calls.append(list(texts))
            if len(calls)==2:raise RuntimeError("time budget")
            return np.asarray([[len(t),1] for t in texts],dtype=np.float32)
        cache=self.raw/"cache"
        with patch("master_navigation_v2.encode_bounded",side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError,"time budget"):encode_cached(model,texts,cache,"revision")
        with patch("master_navigation_v2.encode_bounded",side_effect=lambda model,texts,prompt:np.asarray([[len(t),1] for t in texts],dtype=np.float32)) as encode:
            result=encode_cached(model,texts,cache,"revision")
        self.assertEqual(result.shape,(20,2))
        self.assertEqual(len(encode.call_args.args[1]),4)
