import copy
import csv
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src/collect"))
import test_repository_screening as fixtures
from navigation_fixtures import manifest as exclusion_manifest
from navigation_exclusions import Exclusions
from navigation_resume import read, write, candidate_digest
from screening_common import ScreeningClient, RequestBudget, key, jsonl, sha, MODEL_REVISION
from screen_repository_metadata import screen_metadata
from screen_repository_prs import observe_prs, validate_prs
from rank_repository_candidates import rank, VERSION
from master_navigation_v2 import repo_collect
from prepare_screened_pilot import prepare, HANDOFF, validate_repository
from apply_screened_handoff import apply
from evaluate_screened_pilot import evaluate, bootstrap_yield, reuse_receipt


class ScreenedPilotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.template = Path(cls.temporary.name)
        cls.build_template()

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    @classmethod
    def build_template(cls):
        root = cls.template; screening = root/"screening"; contract = {"session": "screening-test", "quota": 10}
        digest = key(contract); all_rows = []
        for shard in range(20):
            write(screening/str(shard)/"screening_config.json", {"shard_index": shard})
            write(screening/str(shard)/"input_provenance.json", contract)
        for index in range(50):
            fixture = fixtures.RepositoryScreeningTests("test_completed_response_cache_resumes_with_zero_requests")
            fixture.setUp()
            try:
                identity = index+1; repo = f"owner/repo-{index:02d}"
                fixture.root = screening/str(index % 20)/"repos"/str(identity)
                fixture.metadata.update(id=identity, full_name=repo, html_url="https://github.com/"+repo)
                fixture.candidate.update(repo_id=identity, repo=repo, url="https://github.com/"+repo)
                count = 7 if index == 49 else 10
                fixture.pr.update(body=" and ".join(f"closes #{number}" for number in range(42, 42+count)),
                                  html_url="https://github.com/"+repo+"/pull/1")
                def request(url, token):
                    return fixture.request(url.replace("/repositories/"+str(identity), "/repositories/1"), token)
                client = ScreeningClient(fixture.root, RequestBudget(100, 30), token="test", request=request)
                metadata = screen_metadata(fixture.candidate, client, fixture.excluded, set(), set())
                linked, scope = observe_prs(metadata, client)
                result = validate_prs(metadata, client, fixture.excluded, linked, scope)
                result.update(input_digest=digest, cache_shard=index % 20, cache_path="repos/"+str(identity))
                write(fixture.root/"screening_result.json", result); all_rows.append(result)
            finally:
                fixture.doCleanups()
        for index in range(51, 1401):
            all_rows.append({"repo_id": index, "repo": "reserve/repo-"+str(index),
                             "status": "INSUFFICIENT_EVIDENCE", "accepted_unique": 0,
                             "linked_prs_checked": 0, "successful_prs": 0, "M_mid": None, "input_digest": digest})
        ranking = root/"ranking"; ranking.mkdir()
        ranked = rank(all_rows); jsonl(ranking/"repository_ranking.jsonl", ranked)
        write(ranking/"screening_summary.json", {"status": "COMPLETE", "repositories": 1400,
              "ranking_version": VERSION, "input_digest": digest})
        write(ranking/"checksums.json", {p.name: sha(p) for p in ranking.iterdir()})
        protocol = dict(model_revision=MODEL_REVISION, embedding_max_tokens=2048, raw_depth=8,
                        max_functions=15000, path_safety_limit=0, protocol="typed-v2-full-source-v1")
        import hashlib
        protocol["graph_sha256"] = hashlib.sha256((Path(__file__).resolve().parents[1]/"src/collect/typed_call_graph.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        frozen = root/"frozen"; baseline = frozen/"baseline"
        old = {"row": {"repo_id": 9000, "issue_number": 1, "repo": "baseline/repo"},
               "valid": True, "row_sha256": "frozen", "result": {"case": "case1"},
               "selection": {"index": {"informative_states": 1}}}
        jsonl(baseline/"unique_issues.jsonl", [old])
        with (baseline/"inventory.csv").open("w", encoding="utf8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["repo_id", "repo", "collection_status"])
            writer.writeheader(); writer.writerow({"repo_id": 9000, "repo": "baseline/repo", "collection_status": "completed_scope"})
        write(baseline/"summary.json", {"status": "COMPLETE", "raw_unique": 1, "evaluated_unique": 1,
              "selected_unique_issues": 1, "missing_shards": [], "backlog_pending": 0, "integrity_errors": 0,
              "benchmark_overlap": 0, "retrieval_protocol": protocol})
        write(frozen/"exclusions.json", exclusion_manifest())
        write(frozen/"session.json", {"baseline_run": "123"})
        (frozen/"model_revision.txt").write_text(MODEL_REVISION)
        write(root/"provenance.json", {"run_id": "456", "head_sha": "head", "artifacts": [
              {"name": f"screening-cache-{n}", "id": n+1, "digest": "sha256:test", "size_in_bytes": 100} for n in range(20)]})
        prepare(ranking, screening, frozen, root/"pilot", [root/"provenance.json"])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        shutil.copytree(self.template/"pilot", self.root/"pilot")
        self.master = self.root/"pilot/master-input"

    def configure(self, shard):
        dest = self.root/f"out-{shard}"
        protocol = read(self.master/"pilot_manifest.json")["retrieval_protocol"]
        write(dest/"config.json", {**protocol, "shard_index": shard, "shard_count": 20,
              "max_issues_per_repo": 10, "candidate_digest": candidate_digest(self.master/"candidates.txt")})
        return dest

    def test_freezes_50_and_partial_handoff_is_not_fake_complete(self):
        manifest = read(self.master/"pilot_manifest.json")
        self.assertEqual(len(manifest["repositories"]), 50)
        # Sorted candidate 49 belongs to shard 9; it has only seven confirmed issues.
        dest = self.configure(9)
        apply(self.root/"pilot/handoff/9", self.master, dest)
        partial = dest/"repos/owner__repo-49"
        self.assertFalse((partial/"collection.json").exists())
        self.assertEqual(len(list(partial.glob("issues/*/issue.json"))), 7)
        full = dest/"repos/owner__repo-09"
        self.assertEqual(read(full/"collection.json")["report"]["stop_reason"], "quota_reached")
        self.assertFalse(read(full/"collection.json")["report"]["all_history_complete"])
        args = SimpleNamespace(max_prs=200, max_issues_per_repo=10, pr_pages=20, min_stars=100, max_size_kb=150000)
        with patch("screening_common.api", side_effect=AssertionError("valid cache was fetched again")):
            rows, report = repo_collect("owner/repo-49", args, Exclusions([read(self.master/"exclusions.json")]), partial, token="test")
        self.assertEqual(len(rows), 7)
        receipt = reuse_receipt(dest, self.root/"reuse.json")
        row = next(r for r in receipt if r["repo_id"] == "50")
        self.assertEqual(row["pilot_http_attempts"], 0)
        self.assertTrue(row["cached_rows_retained"])

    def test_corrupt_source_and_wrong_protocol_fail_before_install(self):
        source = self.root/"pilot/handoff/0"; dest = self.configure(0)
        path = next(source.glob("repos/*/source_cache/*.json")); path.write_text('{"text":"changed"}')
        with self.assertRaisesRegex(ValueError, "checksum"):
            apply(source, self.master, dest)
        self.assertFalse((dest/"repos").exists())
        config = read(dest/"config.json"); config["embedding_max_tokens"] = 1024; write(dest/"config.json", config)
        with self.assertRaisesRegex(ValueError, "protocol"):
            apply(self.root/"pilot/handoff/1", self.master, dest)

    def test_refuses_not_enough_eligible_repositories(self):
        ranking = self.root/"not-enough"; shutil.copytree(self.template/"ranking", ranking)
        rows = [json.loads(s) for s in (ranking/"repository_ranking.jsonl").read_text().splitlines()]
        rows[0]["pilot_eligible"] = False; jsonl(ranking/"repository_ranking.jsonl", rows)
        write(ranking/"checksums.json", {p.name: sha(p) for p in ranking.iterdir() if p.name != "checksums.json"})
        with self.assertRaisesRegex(ValueError, "fewer than 50"):
            prepare(ranking, self.template/"screening", self.template/"frozen", self.root/"blocked", [self.template/"provenance.json"])
        self.assertFalse((self.root/"blocked").exists())

    def test_nonselected_budget_partial_is_retained_without_blocking_50_valid_repos(self):
        ranking = self.root/"partial-ranking"; shutil.copytree(self.template/"ranking", ranking)
        rows = [json.loads(s) for s in (ranking/"repository_ranking.jsonl").read_text().splitlines()]
        rows[-1].update(status="PARTIAL", stop_reason="screening_request_or_time_budget")
        summary = read(ranking/"screening_summary.json"); summary["status"] = "PARTIAL"
        def save():
            jsonl(ranking/"repository_ranking.jsonl", rows); write(ranking/"screening_summary.json", summary)
            write(ranking/"checksums.json", {p.name: sha(p) for p in ranking.iterdir() if p.name != "checksums.json"})
        save()
        frozen = prepare(ranking, self.template/"screening", self.template/"frozen", self.root/"partial-pilot",
                         [self.template/"provenance.json"])
        self.assertEqual((frozen["count"], frozen["source_screening_status"], frozen["deferred_repository_count"]), (50, "PARTIAL", 1))
        self.assertNotIn(str(rows[-1]["repo_id"]), {str(r["repo_id"]) for r in frozen["repositories"]})
        self.assertEqual(read(self.root/"partial-pilot/ranking/screening_summary.json")["status"], "PARTIAL")
        rows[-1]["stop_reason"] = "GitHub API 401"; save()
        with self.assertRaisesRegex(ValueError, "non-budget"):
            prepare(ranking, self.template/"screening", self.template/"frozen", self.root/"bad-pilot", [self.template/"provenance.json"])
        rows[-1].update(status="PARTIAL", stop_reason="screening_request_or_time_budget")
        summary["status"] = "COMPLETE"; save()
        with self.assertRaisesRegex(ValueError, "disagrees"):
            prepare(ranking, self.template/"screening", self.template/"frozen", self.root/"false-complete", [self.template/"provenance.json"])

    def test_pilot_prediction_status_must_match_actual_cache_status(self):
        handoff = read(self.root/"pilot/handoff/0/handoff.json")
        prediction = {**handoff["repositories"][0]["prediction"], "status": "PARTIAL"}
        cached = self.root/"pilot/handoff/0/repos"/prediction["repo"].replace("/", "__")
        excluded = Exclusions([read(self.master/"exclusions.json")])
        with self.assertRaisesRegex(ValueError, "cached screening result"):
            validate_repository(cached, prediction, excluded)

    def readiness(self, selected_per_repo=3):
        manifest = read(self.master/"pilot_manifest.json")
        baseline = self.root/"pilot/navigation-baseline"; report = self.root/"report"
        prior = [json.loads(s) for s in (baseline/"unique_issues.jsonl").read_text().splitlines()]
        current = copy.deepcopy(prior); inventory = []; receipts = []
        for prediction in manifest["repositories"]:
            rid = str(prediction["repo_id"]); count = prediction["accepted_unique"]
            for issue in range(count):
                current.append({"row": {"repo_id": rid, "repo": prediction["repo"], "issue_number": issue}, "valid": True,
                                "selection": {"index": {"informative_states": 1}} if issue < selected_per_repo else None})
            inventory.append({"repo_id": rid, "repo": prediction["repo"], "collection_status": "completed_scope", "pending": 0})
            receipts.append({"repo_id": rid, "schema": HANDOFF, "input_digest": manifest["input_digest"],
                             "cached_rows_retained": True, "confirmed_from_cache": count,
                             "canonical_from_cache": count, "incremental_raw": 0, "timed_evaluations": count})
        jsonl(report/"unique_issues.jsonl", current)
        with (report/"inventory.csv").open("w", encoding="utf8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["repo_id", "repo", "collection_status", "pending"])
            writer.writeheader(); writer.writerows(inventory)
        summary = read(baseline/"summary.json")
        summary.update(raw_unique=len(current), evaluated_unique=len(current), selected_unique_issues=1+50*selected_per_repo)
        write(report/"summary.json", summary); write(self.root/"receipts.json", {"repositories": receipts})
        return evaluate(self.master/"pilot_manifest.json", baseline, report, self.root/"pilot/ranking", [self.root/"receipts.json"], self.root/"readiness")

    def test_raw_success_still_holds_if_selected_projection_is_insufficient(self):
        result = self.readiness()
        self.assertEqual((result["decision"], result["repositories"], result["raw"]), ("HOLD", 50, 497))
        self.assertEqual(result["remaining_conservative_selected"], 0)
        self.assertTrue(any("selected_projection" in r for r in result["reasons"]))
        self.assertEqual(result["repository_bootstrap"]["denominator"], 50)
        # One B repository cannot calibrate every remaining B repository.
        self.assertEqual(result["tier_bootstrap"]["B"]["q10"], 0)

    def test_changed_baseline_and_missing_reuse_are_hold(self):
        self.readiness()
        report = self.root/"report"; rows = [json.loads(s) for s in (report/"unique_issues.jsonl").read_text().splitlines()]
        rows[0]["result"]["case"] = "changed"; jsonl(report/"unique_issues.jsonl", rows)
        receipts = read(self.root/"receipts.json"); receipts["repositories"].pop(); write(self.root/"receipts.json", receipts)
        result = evaluate(self.master/"pilot_manifest.json", self.root/"pilot/navigation-baseline", report,
                          self.root/"pilot/ranking", [self.root/"receipts.json"], self.root/"readiness")
        self.assertIn("baseline_evaluation_or_selection_changed", result["reasons"])
        self.assertIn("missing_or_unexpected_cache_reuse_receipts", result["reasons"])

    def test_pass_requires_calibrated_remaining_pool_productivity(self):
        self.readiness()
        ranking = self.root/"pilot/ranking/repository_ranking.jsonl"
        values = [json.loads(s) for s in ranking.read_text().splitlines()]
        for row in values:
            if row["tier"] == "Unknown":
                row.update(tier="A", conservative_raw=10)
        jsonl(ranking, values)
        manifest_path = self.master/"pilot_manifest.json"; manifest = read(manifest_path)
        manifest["ranking_sha256"] = sha(ranking); write(manifest_path, manifest)
        result = evaluate(manifest_path, self.root/"pilot/navigation-baseline", self.root/"report",
                          ranking.parent, [self.root/"receipts.json"], self.root/"readiness")
        self.assertEqual(result["decision"], "PASS", result["reasons"])
        self.assertGreater(result["remaining_conservative_selected"], result["selected_shortfall"])

    def test_repository_bootstrap_keeps_zero_yield_denominator(self):
        metrics = [{"evaluated": 10, "selected": 0} for _ in range(49)] + [{"evaluated": 10, "selected": 10}]
        result = bootstrap_yield(metrics, draws=1000)
        self.assertEqual(result["denominator"], 50)
        self.assertEqual(result["q10"], 0)
        self.assertLess(result["q90"], .1)


if __name__ == "__main__":
    unittest.main()
