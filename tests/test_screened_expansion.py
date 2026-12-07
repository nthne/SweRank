import copy
import json
from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src/collect"))
import test_screened_pilot as pilot_fixtures
from evaluate_screened_pilot import evaluate, records
from navigation_exclusions import Exclusions
from navigation_resume import read, write
from prepare_screened_expansion import verify_gate, validate_report, exclusion_union, check_batch, check_remaining, goal_complete
from prepare_screened_pilot import choose_batch, prepare
from screening_common import jsonl, sha


class ScreenedExpansionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pilot_fixtures.ScreenedPilotTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        pilot_fixtures.ScreenedPilotTests.tearDownClass()

    def setUp(self):
        self.fixture = pilot_fixtures.ScreenedPilotTests("test_raw_success_still_holds_if_selected_projection_is_insufficient")
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.baseline = self.root/"pilot/navigation-baseline"
        self.pilot_input = self.root/"pilot/master-input"
        self.ranking = self.root/"pilot/ranking"

    def pass_gate(self):
        self.fixture.readiness()
        path = self.ranking/"repository_ranking.jsonl"
        values = records(path)
        for row in values:
            if row["tier"] == "Unknown": row.update(tier="A", conservative_raw=10)
        jsonl(path, values)
        manifest_path = self.pilot_input/"pilot_manifest.json"; manifest = read(manifest_path)
        manifest["ranking_sha256"] = sha(path); write(manifest_path, manifest)
        write(self.ranking/"checksums.json", {p.name: sha(p) for p in self.ranking.iterdir() if p.name != "checksums.json"})
        result = evaluate(manifest_path, self.baseline, self.root/"report", self.ranking,
                          [self.root/"receipts.json"], self.root/"readiness")
        self.assertEqual(result["decision"], "PASS")
        shutil.copytree(self.root/"report", self.root/"latest")
        return result

    def verify(self):
        return verify_gate(self.root/"readiness", self.pilot_input, self.baseline,
                           self.root/"report", self.ranking, self.root/"latest", 123,
                           self.root/"verification")

    def test_hold_cannot_be_changed_to_pass_without_reproducing_evidence(self):
        self.fixture.readiness()
        shutil.copytree(self.root/"report", self.root/"latest")
        with self.assertRaisesRegex(ValueError, "has not passed"):
            self.verify()
        path = self.root/"readiness/scale_readiness.json"; gate = read(path)
        gate.update(decision="PASS", reasons=[]); write(path, gate)
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            self.verify()

    def test_real_gate_reproduction_pins_report_manifest_and_ranking(self):
        self.pass_gate(); proof = self.verify()
        self.assertTrue(proof["verified"])
        self.assertEqual(proof["decision"], "PASS")
        self.assertEqual(proof["pilot_report_sha256"], sha(self.root/"report/unique_issues.jsonl"))
        self.assertEqual(proof["ranking_sha256"], sha(self.ranking/"repository_ranking.jsonl"))
        self.assertEqual(proof["baseline_sha256"], sha(self.root/"latest/unique_issues.jsonl"))

    def test_changed_gate_report_is_rejected_before_preparation(self):
        self.pass_gate()
        path = self.root/"report/unique_issues.jsonl"; path.write_bytes(path.read_bytes()+b"\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.verify()

    def test_latest_baseline_must_preserve_every_validated_gate_row(self):
        self.pass_gate()
        latest = self.root/"latest"; rows = records(latest/"unique_issues.jsonl")
        rows[0]["result"]["case"] = "changed"
        jsonl(latest/"unique_issues.jsonl", rows)
        with self.assertRaisesRegex(ValueError, "lost or changed"):
            self.verify()

    def test_goal_guard_stops_before_another_expansion_batch(self):
        result = self.pass_gate(); latest = self.root/"latest"
        rows = records(latest/"unique_issues.jsonl")
        summary = read(latest/"summary.json")
        needed = 1000-summary["selected_unique_issues"]
        rows += [{"row": {"repo_id": 9001, "issue_number": n}, "valid": True,
                  "selection": {"index": {"informative_states": 1}}} for n in range(needed)]
        jsonl(latest/"unique_issues.jsonl", rows)
        summary.update(raw_unique=len(rows), evaluated_unique=len(rows), selected_unique_issues=1000)
        write(latest/"summary.json", summary)
        with self.assertRaisesRegex(ValueError, "goal reached"):
            self.verify()

    def test_new_batch_excludes_completed_zero_yield_and_prior_pilot_ids(self):
        rows = [{"repo_id": n, "repo": f"new/repo-{n}", "pilot_eligible": True,
                 "tier": "A", "status": "QUOTA_CONFIRMED"} for n in range(1, 102)]
        excluded = Exclusions([read(self.pilot_input/"exclusions.json")])
        chosen = choose_batch(rows, {str(n) for n in range(1, 51)}, {"new/repo-51"}, excluded, 50)
        self.assertEqual([r["repo_id"] for r in chosen], list(range(52, 102)))
        with self.assertRaisesRegex(ValueError, "fewer than 50"):
            choose_batch(rows, {str(n) for n in range(1, 52)}, {"new/repo-52"}, excluded, 50)

    def test_shared_handoff_freezes_expansion_scope_and_requires_verified_gate(self):
        self.pass_gate(); proof = self.verify()
        template = self.fixture.template
        with self.assertRaisesRegex(ValueError, "verified PASS"):
            prepare(self.ranking, template/"screening", template/"frozen", self.root/"blocked",
                    [template/"provenance.json"], scope="screened_expansion")
        with self.assertRaisesRegex(ValueError, "baseline changed"):
            prepare(self.ranking, template/"screening", template/"frozen", self.root/"blocked-baseline",
                    [template/"provenance.json"], scope="screened_expansion", gate=proof)
        # Exercise the shared factory with a synthetic descriptor for its separate baseline fixture.
        # The public expansion entry point independently recomputes and binds the real descriptor above.
        proof = {**proof, "baseline_sha256": sha(template/"frozen/baseline/unique_issues.jsonl"),
                 "baseline_inventory_sha256": sha(template/"frozen/baseline/inventory.csv")}
        frozen = prepare(self.ranking, template/"screening", template/"frozen", self.root/"batch",
                         [template/"provenance.json"], scope="screened_expansion", gate=proof,
                         baseline_run=789, batch_id="expansion-screened-001")
        self.assertEqual((frozen["scope"], frozen["count"], frozen["baseline_run"]), ("screened_expansion", 50, "789"))
        self.assertEqual(read(self.root/"batch/master-input/batch.json")["max_issues_per_repo"], 10)
        self.assertEqual(frozen["scale_gate"]["gate_run"], "123")

    def test_pending_report_and_benchmark_alias_union_fail_closed(self):
        self.pass_gate(); latest = self.root/"latest"
        summary = read(latest/"summary.json"); summary["backlog_pending"] = 1
        write(latest/"summary.json", summary)
        with self.assertRaisesRegex(ValueError, "complete validated"):
            validate_report(latest)
        previous = read(self.pilot_input/"exclusions.json"); current = copy.deepcopy(previous)
        old = current["repository_identities"][0]["full_name"]
        current["repository_identities"][0].update(full_name="renamed/benchmark", aliases=[old])
        current["excluded_repos"].append("renamed/benchmark")
        combined = exclusion_union(previous, current)
        excluded = Exclusions([combined])
        self.assertTrue(excluded.matches(current["repository_identities"][0]["id"], "renamed/benchmark", old))

    def test_completed_batch_checks_scope_and_preserves_previous_rows(self):
        self.pass_gate()
        manifest = read(self.pilot_input/"pilot_manifest.json")
        result = check_batch(self.baseline, self.root/"latest", manifest)
        self.assertEqual((result["decision"], result["raw"], result["selected"]), ("PASS", 497, 150))
        path = self.root/"latest/unique_issues.jsonl"; values = records(path)
        values[0]["result"]["case"] = "changed"; jsonl(path, values)
        with self.assertRaisesRegex(ValueError, "frozen baseline"):
            check_batch(self.baseline, self.root/"latest", manifest)

    def test_remaining_projection_holds_when_actual_progress_cannot_meet_goal(self):
        gate = self.pass_gate()
        self.assertEqual(check_remaining(self.ranking, gate, self.root/"latest")["decision"], "PASS")
        for value in gate["tier_bootstrap"].values(): value["q10"] = 0
        self.assertEqual(check_remaining(self.ranking, gate, self.root/"latest")["decision"], "HOLD")

    def test_goal_with_pending_work_does_not_block_finishing_the_current_batch(self):
        summary = {"status": "COMPLETE", "selected_unique_issues": 1000, "missing_shards": [],
                   "backlog_pending": 0, "integrity_errors": 0, "benchmark_overlap": 0}
        self.assertTrue(goal_complete(summary))
        self.assertFalse(goal_complete({**summary, "status": "PARTIAL", "backlog_pending": 1, "goal_reached": True}))
        self.assertFalse(goal_complete({**summary, "missing_shards": [1], "goal_reached": True}))


if __name__ == "__main__":
    unittest.main()
