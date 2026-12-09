import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/collect"))
from navigation_resume import read, write
from navigation_fixtures import shard, issue, partial
from publish_navigation_shard import publish
from aggregate_navigation_indexes import aggregate
from master_navigation_report import summarize
from merge_navigation_indexes import supplement


class PipelineTests(unittest.TestCase):
    def test_failed_restore_cannot_publish_empty_backlog_index(self):
        raw=shard(self.base/"empty")
        output=self.base/"index"
        self.assertFalse(publish(raw,self.base/"selected",output,"master-selected-0",mode="backlog"))
        self.assertFalse((output/"index.json").exists())

    def test_model_install_failure_cannot_publish_empty_expansion(self):
        raw=shard(self.base/"empty")
        output=self.base/"index"
        self.assertFalse(publish(raw,self.base/"selected",output,"master-selected-0",mode="expansion"))
        self.assertFalse((output/"index.json").exists())

    def test_scoped_resume_preserves_prior_shards_and_requires_monotonic_results(self):
        import hashlib,shutil
        prior=self.base/"prior"
        for n in (0,1):
            raw=shard(self.base/f"raw-{n}",n,2)
            row,d=issue(raw,n+1);partial(raw,[row])
            self.assertTrue(publish(raw,self.base/f"sel-{n}",prior/f"master-index-{n}",f"master-selected-{n}"))
        current=self.base/"current"
        shutil.copytree(prior/"master-index-1",current/"master-index-1")
        supplement(current,prior)
        self.assertTrue((current/"master-index-0/index.json").exists())
        data=read(current/"master-index-1/index.json")
        file=current/"master-index-1/instances.jsonl"
        rows=[json.loads(l) for l in file.read_text().splitlines()]
        rows[0]["valid"]=False
        file.write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf8")
        data["instances_sha256"]=hashlib.sha256(file.read_bytes()).hexdigest();write(current/"master-index-1/index.json",data)
        with self.assertRaisesRegex(ValueError,"lost or changed"):
            supplement(current,prior)

    def test_scoped_resume_rejects_protocol_mismatch(self):
        import shutil
        self.publish(0)
        prior=self.base/"indexes"
        current=self.base/"current"
        shutil.copytree(prior/"0",current/"master-index-0")
        data=read(current/"master-index-0/index.json");data["config"]["model_revision"]="wrong"
        write(current/"master-index-0/index.json",data)
        with self.assertRaisesRegex(ValueError,"protocol"):
            supplement(current,prior)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def publish(self, index=0, issue_no=1, instance=None, merged="2020-01-01"):
        raw = shard(self.base / f"raw{index}", index, 2)
        row, _ = issue(raw, issue_no, instance, merged); partial(raw, [row])
        self.assertTrue(publish(raw, self.base / f"selected{index}", self.base / "indexes" / str(index), f"master-selected-{index}"))
        return raw

    def test_missing_shards_are_partial_and_dedup_uses_earliest_pr(self):
        self.publish(0, instance="late", merged="2022-01-01")
        summary = aggregate(self.base / "indexes", self.base / "report", 2)
        self.assertEqual(summary["status"], "PARTIAL")
        self.assertEqual(summary["missing_shards"], [1])
        self.publish(1, instance="early", merged="2020-01-01")
        summary = aggregate(self.base / "indexes", self.base / "report2", 2)
        self.assertEqual(summary["raw_unique"], 1)
        self.assertEqual(summary["selected_unique_issues"], 1)
        paths = [json.loads(l) for l in (self.base / "report2/canonical_paths.jsonl").read_text().splitlines()]
        self.assertEqual(paths[0]["instance_id"], "early")

    def test_later_selected_cannot_hide_earlier_pending(self):
        self.publish(0, instance="late", merged="2022-01-01")
        raw = shard(self.base / "raw1", 1, 2)
        row, d = issue(raw, instance="early", merged="2020-01-01"); (d / "result.json").unlink()
        partial(raw, [row])
        self.assertTrue(publish(raw, self.base / "selected1", self.base / "indexes/1", "master-selected-1"))
        result = aggregate(self.base / "indexes", self.base / "report", 2)
        self.assertEqual((result["selected_unique_issues"], result["backlog_pending"]), (0, 1))

    def test_report_uses_materialized_selection_and_valid_results(self):
        raw = self.publish(0)
        result = summarize(raw, self.base / "report", 2, self.base / "selected0")
        self.assertEqual(result["selected_unique_issues"], 1)
        self.assertEqual(result["missing_shards"], [1])
        self.assertEqual(result["status"], "PARTIAL")

    def test_tampered_shard_index_is_rejected(self):
        self.publish(0)
        (self.base / "indexes/0/instances.jsonl").write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            aggregate(self.base / "indexes", self.base / "report", 2)

    def test_processing_failure_fails_worker_and_aggregate_with_issue_details(self):
        raw = shard(self.base/"raw", 0, 1)
        row, directory = issue(raw)
        partial(raw, [row])
        (directory/"result.json").unlink()
        write(directory/"error.json", {"instance_id": row["instance_id"], "error": "corpus_too_large"})
        self.assertFalse(publish(raw, self.base/"selected", self.base/"indexes/0", "master-selected-0"))
        result = aggregate(self.base/"indexes", self.base/"report", 1)
        self.assertEqual((result["status"], result["backlog_pending"], result["processing_errors"]), ("FAILED", 1, 1))
        failure = read(self.base/"report/errors.json")[0]
        self.assertEqual((failure["kind"], failure["error"], failure["repo"], failure["issue_number"], failure["max_functions"]),
                         ("processing_failure", "corpus_too_large", "owner/repo", 1, 15000))
        self.assertEqual(read(directory/"issue.json"), row)

    def test_recovered_valid_result_ignores_stale_processing_error(self):
        raw = shard(self.base/"raw", 0, 1)
        row, directory = issue(raw)
        partial(raw, [row])
        write(directory/"error.json", {"instance_id": row["instance_id"], "error": "prior_interruption"})
        self.assertTrue(publish(raw, self.base/"selected", self.base/"indexes/0", "master-selected-0"))
        result = aggregate(self.base/"indexes", self.base/"report", 1)
        self.assertEqual((result["processing_errors"], result["integrity_errors"], result["backlog_pending"]), (0, 0, 0))

    def test_oversized_corpus_reports_actual_count_before_embedding(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import master_navigation_v2 as collector
        row = {"instance_id": "oversized", "base_commit": "abc"}
        raw = self.base/"repo"; directory = raw/"issues/oversized"
        write(directory/"snapshot.json", {"commit": "abc"})
        symbols = {str(i): SimpleNamespace(path="src/a.py") for i in range(3)}
        with patch.object(collector, "source_snapshot", return_value=self.base), \
             patch.object(collector, "cached_graph", return_value=(symbols, [], {})), \
             patch.object(collector, "encode_cached") as encode:
            with self.assertRaisesRegex(ValueError, "corpus_too_large: source_functions=3; max_functions=2"):
                collector.evaluate_issue(row, raw, SimpleNamespace(max_functions=2), object(), self.base)
            encode.assert_not_called()
        self.assertEqual(read(directory/"issue.json"), row)
        self.assertEqual(len(read(directory/"graph.json")["nodes"]), 3)

    def test_cross_batch_caps_keep_retrieval_protocol_and_global_counts(self):
        self.publish(0)
        aggregate(self.base / "indexes", self.base / "baseline", 2)
        raw = shard(self.base / "expansion", 1, 2)
        config = read(raw / "config.json"); config["max_issues_per_repo"] = 10
        write(raw / "config.json", config)
        row, _ = issue(raw, 2); partial(raw, [row])
        self.assertTrue(publish(raw,self.base/"selected-expansion",self.base/"next-index", "master-selected-1"))
        result = aggregate(self.base/"next-index",self.base/"global",2,self.base/"baseline")
        self.assertEqual((result["raw_unique"],result["selected_unique_issues"]),(2,2))
        self.assertTrue(result["baseline_used"])

    def test_new_watcher_metrics_remain_compatible(self):
        from watch_navigation_run import progress_from_artifacts
        value=progress_from_artifacts([{"name":"progress-s0-e10-n2-m1-r8-a21-b16-z32-c2-p11-gembedding-t100",
                                        "id":1,"created_at":"now"}])["0"]
        self.assertEqual((value["canonical_selected"],value["pending_unique"]),(2,11))
