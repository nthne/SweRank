import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src/collect"))
from navigation_resume import read, write
from navigation_exclusions import Exclusions
from navigation_fixtures import manifest
from screening_common import ScreeningClient, RequestBudget, BudgetExceeded, recover_audit, key, jsonl
from screen_repository_metadata import screen_metadata
from screen_repository_prs import observe_prs, validate_prs
from sample_sweloc import RateLimitDeferred
from screening_common import inputs, sha
from screen_navigation_repositories import screen
from rank_repository_candidates import export


class RepositoryScreeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.excluded = Exclusions([manifest()])
        self.candidate = dict(repo_id=1, repo="owner/repo", url="https://github.com/owner/repo", pool="primary")
        self.metadata = dict(id=1, full_name="owner/repo", html_url="https://github.com/owner/repo",
                             language="Python", has_issues=True, stargazers_count=100, size=100)
        self.pr = dict(number=1, body="Fixes #42 and closes #43", merged_at="2020-01-02",
                       created_at="2020-01-01", base={"sha": "a"*40}, head={"sha": "b"*40},
                       html_url="https://github.com/owner/repo/pull/1")
        self.calls = []; self.fail_files = False

    def request(self, url, token):
        self.calls.append(url)
        if url == "/repositories/1":
            return self.metadata
        if "/pulls?state=" in url:
            return [self.pr]
        if url.endswith("/pulls/1"):
            return {**self.pr, "changed_files": 3}
        if "/pulls/1/files?" in url:
            if self.fail_files:
                raise RuntimeError("GitHub API 503: temporary failure")
            return [
                {"filename": "src/a.py", "status": "modified", "deletions": 1, "additions": 1,
                 "patch": "@@ -1,2 +1,2 @@\n def fix():\n-    return 1\n+    return 2\n"},
                {"filename": "tests/test_a.py", "status": "added"},
                {"filename": "docs/fix.md", "status": "modified"},
            ]
        if "/contents/" in url:
            text = "def fix():\n    return " + ("1" if "ref="+"a"*40 in url else "2") + "\n"
            return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        if "/issues/" in url:
            return dict(state="closed", title="bug", body="full issue text", html_url="issue",
                        created_at="2019", updated_at="2020-02-01")
        raise AssertionError("Unexpected network request " + url)

    def client(self, maximum=100):
        return ScreeningClient(self.root, RequestBudget(maximum, 30), token="test", request=self.request)

    def test_shared_validator_accepts_test_doc_edits_and_multi_issue_pr(self):
        client = self.client()
        metadata = screen_metadata(self.candidate, client, self.excluded, set(), set())
        prs, scope = observe_prs(metadata, client)
        result = validate_prs(metadata, client, self.excluded, prs, scope)
        self.assertEqual((result["accepted_unique"], result["successful_prs"], result["linked_prs_checked"]), (2, 1, 1))
        rows = [json.loads(line) for line in (self.root/"accepted_issues.jsonl").read_text().splitlines()]
        self.assertEqual({r["issue_number"] for r in rows}, {42, 43})
        self.assertTrue(all(r["target"] == "src/a.py/fix" and r["query"] == "bug\nfull issue text" for r in rows))
        self.assertFalse((self.root/"collection.json").exists())

    def test_completed_response_cache_resumes_with_zero_requests(self):
        client = self.client()
        metadata = screen_metadata(self.candidate, client, self.excluded, set(), set())
        prs, scope = observe_prs(metadata, client)
        validate_prs(metadata, client, self.excluded, prs, scope)
        self.calls.clear()
        client = self.client(0)
        metadata = screen_metadata(self.candidate, client, self.excluded, set(), set())
        prs, scope = observe_prs(metadata, client)
        result = validate_prs(metadata, client, self.excluded, prs, scope)
        self.assertEqual(result["accepted_unique"], 2)
        self.assertEqual(self.calls, [])

    def test_budget_and_transient_errors_are_not_rejections(self):
        client = self.client(1)
        metadata = screen_metadata(self.candidate, client, self.excluded, set(), set())
        with self.assertRaises(BudgetExceeded):
            observe_prs(metadata, client)
        client = self.client()
        prs, scope = observe_prs(metadata, client)
        self.fail_files = True
        with self.assertRaises(RateLimitDeferred):
            validate_prs(metadata, client, self.excluded, prs, scope)
        progress, audits = recover_audit(self.root)
        self.assertEqual((progress["prs_inspected"], audits, progress["rejections"]), (0, [], {}))
        self.fail_files = False
        result = validate_prs(metadata, self.client(), self.excluded, prs, scope)
        self.assertEqual(result["accepted_unique"], 2)

    def test_identity_rename_and_baseline_or_benchmark_id(self):
        self.metadata["full_name"] = "new/repo"
        self.metadata["html_url"] = "https://github.com/new/repo"
        result = screen_metadata(self.candidate, self.client(), self.excluded, set(), set())
        self.assertEqual(result["repo"], "new/repo")
        count = len(self.calls)
        result = screen_metadata(self.candidate, self.client(), self.excluded, {"1"}, set())
        self.assertEqual(result["status"], "ALREADY_PROCESSED")
        result = screen_metadata({**self.candidate, "repo_id": 999}, self.client(), self.excluded, set(), set())
        self.assertEqual(result["stop_reason"], "benchmark_overlap")
        self.assertEqual(len(self.calls), count)

    def test_private_archived_and_changed_id_rejected(self):
        self.metadata["private"] = True
        self.assertEqual(screen_metadata(self.candidate, self.client(), self.excluded, set(), set())["status"], "REJECTED")
        self.metadata["id"] = 2
        with self.assertRaisesRegex(ValueError, "stable ID"):
            screen_metadata(self.candidate, ScreeningClient(self.root/"new", RequestBudget(2,30), request=self.request), self.excluded, set(), set())

    def test_disabled_pull_requests_are_unavailable_not_exhausted_zero(self):
        self.metadata["has_pull_requests"] = False
        result = screen_metadata(self.candidate, self.client(), self.excluded, set(), set())
        self.assertEqual((result["status"], result["stop_reason"]), ("REJECTED", "pull_requests_disabled"))
        self.assertIsNone(result["observed_linked_prs"])
        self.assertEqual(self.calls, ["/repositories/1"])

    def test_audit_recovers_truncated_tail_and_valid_unterminated_record(self):
        record = {"pr_number": 3, "status": "rejected", "reason": "function_count_2", "rows": []}
        path = self.root/"pr_audit.jsonl"
        path.write_bytes((json.dumps(record)+"\n{bad").encode())
        state, audits = recover_audit(self.root)
        self.assertEqual(state["processed_prs"], [3])
        self.assertEqual(len(list(self.root.glob("pr_audit.truncated-*"))), 1)
        path.write_text(json.dumps(record))
        recover_audit(self.root)
        self.assertTrue(path.read_bytes().endswith(b"\n"))
        path.write_text("{bad}\n"+json.dumps(record)+"\n")
        with self.assertRaisesRegex(ValueError, "corrupt"):
            recover_audit(self.root)

    def test_exactly_100_records_does_not_prove_history_exhaustion(self):
        client = ScreeningClient(self.root, RequestBudget(3,30), request=lambda *args: [
            {**self.pr, "number": i, "merged_at": None} for i in range(100)])
        metadata = {**self.candidate, "status": "METADATA_READY"}
        prs, scope = observe_prs(metadata, client)
        self.assertFalse(scope["history_end_observed"])
        result = validate_prs(metadata, client, self.excluded, prs, scope, linked_budget=0)
        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")

    def test_changed_frozen_pr_is_deferred_not_a_negative(self):
        client = self.client()
        client.frozen_prs["/repos/owner/repo/pulls/1"] = {**self.pr, "head": {"sha": "c"*40}}
        with self.assertRaisesRegex(RateLimitDeferred, "snapshot_changed"):
            client.request("/repos/owner/repo/pulls/1")

    def frozen_inputs(self):
        source, baseline = self.root/"input", self.root/"baseline"
        source.mkdir(); baseline.mkdir()
        names = ["owner/repo", "other/repo"]
        for filename, text in (("candidate_repositories_1.txt", names[0]+"\n"),
                               ("candidate_repositories_1_urls.txt", "https://github.com/"+names[0]+"\n"),
                               ("reserve_repositories.txt", names[1]+"\n")):
            (source/filename).write_bytes(text.encode())
        write(source/"candidate_metadata.json", [
            dict(repo_id=i+1, repo=name, url="https://github.com/"+name, size=100, stars=100)
            for i, name in enumerate(names)])
        write(source/"discovery_metadata.json", dict(status="COMPLETE", requested=1, candidate_count=1,
              reserve_count=1, sha256={p.name: sha(p) for p in source.glob("*.txt")}))
        write(source/"exclusions.json", manifest())
        graph_sha = hashlib.sha256(Path(__file__).resolve().parents[1].joinpath(
            "src/collect/typed_call_graph.py").read_bytes().replace(b"\r\n",b"\n")).hexdigest()
        write(baseline/"summary.json", dict(goal_reached=False, missing_shards=[], backlog_pending=0,
              integrity_errors=0, benchmark_overlap=0, retrieval_protocol=dict(
              model_revision="745d2a06103a66d3cfa600aa52fc0d3523010daa", embedding_max_tokens=2048,
              raw_depth=8, max_functions=15000, path_safety_limit=0,
              protocol="typed-v2-full-source-v1", graph_sha256=graph_sha)))
        (baseline/"inventory.csv").write_text("repo_id,repo,collection_status\n1,owner/repo,completed_scope\n")
        (baseline/"unique_issues.jsonl").write_text("")
        return source, baseline

    def test_input_crlf_checksum_mapping_and_old_pilot(self):
        source, baseline = self.frozen_inputs()
        p = source/"candidate_repositories_1.txt"
        p.write_bytes(p.read_bytes().replace(b"\n",b"\r\n"))
        candidates, _, prior_ids, _, _, _ = inputs(source, baseline, 1, expected_count=2)
        self.assertEqual((len(candidates), prior_ids), (2, {"1"}))
        p.write_bytes(b"changed/repo\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            inputs(source, baseline, 1, expected_count=2)

    def test_complete_pool_and_resume_contract_without_network_replays(self):
        source, baseline = self.frozen_inputs()
        def request(url, token):
            if url == "/repositories/2":
                return {**self.metadata, "id": 2, "full_name": "other/repo",
                        "html_url": "https://github.com/other/repo"}
            if "/pulls?" in url:
                return []
            raise AssertionError("Unexpected request: "+url)
        output = self.root/"screening"
        result = screen(source, baseline, 1, output, shard_count=1, expected_count=2, request=request)
        self.assertEqual(result["status_counts"], {"ALREADY_PROCESSED": 1, "EXHAUSTED_ZERO": 1})
        summary = export(output, self.root/"ranking", expected_count=2)
        self.assertEqual(summary["status"], "COMPLETE")
        result = screen(source, baseline, 1, output, shard_count=1, expected_count=2,
                        max_requests=0, request=lambda *args: self.fail("cache replay called API"))
        self.assertEqual(result["http_attempts"], 0)
        write(source/"candidate_metadata.json", [{**r, "stars": 101} for r in read(source/"candidate_metadata.json")])
        with self.assertRaisesRegex(ValueError, "session/input"):
            screen(source, baseline, 1, output, shard_count=1, expected_count=2, request=request)

    def test_every_http_retry_counts_against_budget(self):
        from urllib.error import HTTPError
        from io import BytesIO
        from sample_sweloc import api
        budget = RequestBudget(1,30)
        error = HTTPError("https://api.github.com/test",503,"temporary",{},BytesIO(b"temporary"))
        with patch("sample_sweloc.urlopen", side_effect=error) as network, patch("sample_sweloc.time.sleep"):
            with self.assertRaises(BudgetExceeded):
                api("/test", "test", on_attempt=budget.before_request)
        error.close()
        self.assertEqual((network.call_count, budget.calls), (1,1))

    def test_partial_after_accepted_pr_refreshes_canonical_view(self):
        source, baseline = self.frozen_inputs()
        self.metadata.update(id=2, full_name="other/repo", html_url="https://github.com/other/repo")
        second = {**self.pr, "number": 2, "merged_at": "2020-01-03", "body": "Fixes #44"}
        def request(url, token):
            if url == "/repositories/2": return self.metadata
            if "/pulls?" in url: return [self.pr, second]
            if url.endswith("/pulls/2"): raise BudgetExceeded("screening_request_or_time_budget")
            return self.request(url.replace("other/repo", "owner/repo"), token)
        output = self.root/"partial-screening"
        summary = screen(source, baseline, 1, output, stage="exact", shard_count=1,
                         expected_count=2, request=request)
        self.assertEqual(summary["status"], "PARTIAL")
        repo = output/"repos/2"
        rows = [json.loads(s) for s in (repo/"accepted_issues.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows, read(repo/"collection_progress.json")["rows"])
        self.assertEqual(read(repo/"screening_result.json")["accepted_unique"], 2)
        self.assertFalse((repo/"collection.json").exists())

    def test_confirmed_quota_does_not_fetch_more_pages_when_other_repos_deepen(self):
        source, baseline = self.frozen_inputs()
        self.metadata.update(id=2, full_name="other/repo", html_url="https://github.com/other/repo")
        self.pr["body"] = " and ".join(f"closes #{n}" for n in range(42, 52))
        def request(url, token):
            if url == "/repositories/2": return self.metadata
            if "/pulls?" in url:
                return [self.pr] + [{**self.pr, "number": n, "merged_at": None} for n in range(2, 101)]
            return self.request(url.replace("other/repo", "owner/repo"), token)
        output = self.root/"quota-screening"
        first = screen(source, baseline, 1, output, stage="exact", shard_count=1, expected_count=2, request=request)
        self.assertEqual(first["accepted_unique"], 10)
        result = screen(source, baseline, 1, output, stage="exact", shard_count=1, expected_count=2,
                        max_pages=20, linked_budget=200, max_requests=0,
                        request=lambda *args: self.fail("quota cache fetched more history"))
        self.assertEqual((result["status"], result["http_attempts"], result["accepted_unique"]), ("COMPLETE", 0, 10))

    def test_screened_pilot_rejects_conflicting_snapshots_when_extending_history(self):
        from types import SimpleNamespace
        from master_navigation_v2 import repo_collect
        client = self.client()
        metadata = screen_metadata(self.candidate, client, self.excluded, set(), set())
        linked, scope = observe_prs(metadata, client)
        validate_prs(metadata, client, self.excluded, linked, scope)
        path = "/repos/owner/repo/pulls?state=closed&sort=updated&direction=desc&per_page=100&page="
        first = [self.pr]+[{**self.pr, "number": n, "merged_at": None} for n in range(2, 101)]
        write(self.root/"pr_pages"/(key(path+"1")+".json"), first)
        write(self.root/"pr_pages"/(key(path+"2")+".json"), [{**self.pr, "body": "Closes #999"}])
        write(self.root/"screening_handoff.json", {"repo_id": 1})
        args = SimpleNamespace(pr_pages=2, max_prs=200, max_issues_per_repo=10, min_stars=100, max_size_kb=150000)
        with patch("screening_common.api", side_effect=AssertionError("frozen cache was fetched again")):
            with self.assertRaisesRegex(ValueError, "inconsistent PR snapshots"):
                repo_collect("owner/repo", args, self.excluded, self.root, token="test")
        self.assertEqual(len(read(self.root/"collection_progress.json")["rows"]), 2)


if __name__ == "__main__":
    unittest.main()
