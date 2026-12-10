"""A filtered target is an audited diagnostic, never a fabricated ranking or selected sample."""
import gzip
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/collect"))
from navigation_fixtures import shard, issue, partial
from navigation_resume import read, write, validate_result
from navigation_scope import excluded_target
from master_navigation_v2 import analyze, repo_collect
from publish_navigation_shard import publish
from aggregate_navigation_indexes import aggregate


class GraphScopeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.raw = shard(self.base / "raw")

    def snapshot(self, directory, row, source="def target():\n    return 1\n", payload=None):
        path = directory.parent.parent / "snapshots/abc.tar.gz"
        if payload is None:
            with tarfile.open(path, "w:gz") as archive:
                data = source.encode()
                entry = tarfile.TarInfo("python/pkg/build/module.py")
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        else:
            path.write_bytes(payload)
        write(directory / "snapshot.json", {"file": path.name, "commit": row["base_commit"],
            "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})

    def diagnostic(self):
        row, directory = issue(self.raw)
        row["target"] = "python/pkg/build/module.py/target"
        write(directory / "issue.json", row)
        graph, ranking = read(directory / "graph.json"), read(directory / "ranking.json")
        symbols = {node["id"]: SimpleNamespace(path=node["path"]) for node in graph["nodes"]}
        result = analyze(row["target"], symbols, graph["edges"], ranking)
        write(directory / "result.json", {**row, **result, "model_max_tokens": 2048})
        with gzip.open(directory / "paths.jsonl.gz", "wt", encoding="utf8"):
            pass
        self.snapshot(directory, row)
        partial(self.raw, [row])
        return row, directory

    def test_scope_filter_does_not_confuse_callable_or_filename_with_directory(self):
        self.assertIsNone(excluded_target("src/module.py/build"))
        self.assertIsNone(excluded_target("src/build.py/function"))
        self.assertIsNone(excluded_target("src/builder/module.py/function"))
        self.assertIsNone(excluded_target("../build/module.py/function"))
        self.assertEqual(excluded_target("python/pkg/build/module.py/target")["excluded_directories"], ["build"])

    def test_old_excluded_target_is_checked_against_snapshot_and_never_selected(self):
        row, directory = self.diagnostic()
        write(directory / "error.json", {"error": "old incomplete result"})
        write(self.raw / "shard_complete.json", {})
        valid, reason = validate_result(directory)
        self.assertTrue(valid, reason)
        self.assertTrue(publish(self.raw, self.base / "selected", self.base / "indexes/0", "master-selected-0"))
        summary = aggregate(self.base / "indexes", self.base / "report", 1)
        self.assertEqual((summary["raw_unique"], summary["evaluated_unique"], summary["selected_unique_issues"],
                          summary["backlog_pending"], summary["integrity_errors"]), (1, 1, 0, 0, 0))
        self.assertEqual(summary["evaluated_case_distribution"], {"target_missing": 1})
        record = json.loads((self.base / "indexes/0/instances.jsonl").read_text(encoding="utf8"))
        self.assertEqual(record["raw_artifact"], "master-shard-0")
        self.assertIn("graph_scope_exclusion", record["result"])
        self.assertFalse(record.get("selection"))

    def test_unexpected_missing_target_still_fails(self):
        row, directory = self.diagnostic()
        row["target"] = "src/ordinary.py/target"
        write(directory / "issue.json", row)
        result = read(directory / "result.json")
        result["target"] = row["target"]
        write(directory / "result.json", result)
        self.assertFalse(validate_result(directory)[0])
        self.assertFalse(analyze("src/ordinary.py/target", {}, [], [])["enumeration_complete"])

    def test_diagnostic_cannot_hide_an_indexed_target(self):
        row, directory = self.diagnostic()
        graph = read(directory / "graph.json")
        graph["nodes"].append({"id": row["target"], "path": "python/pkg/build/module.py"})
        write(directory / "graph.json", graph)
        self.assertFalse(validate_result(directory)[0])

    def test_diagnostic_still_requires_full_production_ranking(self):
        row, directory = self.diagnostic()
        ranking = read(directory / "ranking.json")
        write(directory / "ranking.json", ranking[:-1])
        self.assertIn("production corpus", validate_result(directory)[1])

    def test_diagnostic_source_must_contain_the_exact_target_callable(self):
        row, directory = self.diagnostic()
        self.snapshot(directory, row, source="def different_function():\n    return 1\n")
        self.assertIn("callable is absent", validate_result(directory)[1])

    def test_valid_checksum_of_non_archive_is_not_source_evidence(self):
        row, directory = self.diagnostic()
        self.snapshot(directory, row, payload=b"not a source archive")
        self.assertFalse(validate_result(directory)[0])

    def test_diagnostic_cannot_publish_a_path_or_training_labels(self):
        row, directory = self.diagnostic()
        with gzip.open(directory / "paths.jsonl.gz", "wt", encoding="utf8") as stream:
            stream.write("{}\n")
        self.assertIn("cannot have enumerated", validate_result(directory)[1])
        with gzip.open(directory / "paths.jsonl.gz", "wt", encoding="utf8"):
            pass
        result = read(directory / "result.json")
        result["canonical"] = {"nodes": ["A", "T"]}
        write(directory / "result.json", result)
        self.assertFalse(validate_result(directory)[0])

    def test_new_collection_rejects_filtered_target_before_accepting_issues(self):
        config = SimpleNamespace(min_stars=100, max_size_kb=150000, pr_pages=20,
                                 max_prs=200, max_issues_per_repo=10)
        meta = {"id": 1, "full_name": "owner/repo", "language": "Python", "has_issues": True,
                "size": 10, "stargazers_count": 200}
        pr = {"number": 1, "merged_at": "2020-01-01", "body": "Fixes #2", "base": {"sha": "abc"}, "head": {"sha": "def"}}
        request = Mock(return_value={"changed_files": 0})
        with patch("master_navigation_v2.single_root", return_value=("python/pkg/build/module.py/target", None)):
            rows, report = repo_collect("owner/repo", config, set(), self.raw / "repos/owner__repo",
                request=request, page_reader=Mock(return_value=[]), pr_records=[pr], metadata=meta, token="fixture")
        self.assertEqual(rows, [])
        self.assertEqual(report["rejections"], {"target_outside_graph_scope": 1})
        request.assert_called_once_with("/repos/owner/repo/pulls/1", "fixture")


if __name__ == "__main__":
    unittest.main()
