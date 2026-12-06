import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src/collect"))
from estimate_repository_yield import predictive, estimate
from rank_repository_candidates import rank


class ExpectedYieldTests(unittest.TestCase):
    def row(self, rid=1, a=7, n=20, k=7, M=10, status="LOW_YIELD", size=100):
        return dict(repo_id=str(rid), repo=f"o/r{rid}", status=status, accepted_unique=a,
                    linked_prs_checked=n, successful_prs=k, M_low=M, M_mid=M, M_high=M, size_kb=size)

    def test_uniform_beta_binomial(self):
        result = predictive(0, 0, 0, 4)
        self.assertAlmostEqual(result["mean"], 2)
        self.assertEqual((result["q10"], result["q90"]), (0, 4))

    def test_cap_is_expectation_not_cap_of_mean(self):
        result = predictive(20, 8, 8, 30)
        self.assertGreaterEqual(result["mean"], 8)
        self.assertLess(result["mean"], 10)
        self.assertGreaterEqual(result["q10"], 8)

    def test_no_evidence_or_unknown_remaining_only_confirmed_bound(self):
        for row in (self.row(a=0, n=0, k=0), {**self.row(a=2), "M_mid": None}):
            result = estimate(row)
            self.assertEqual(result["expected_raw"], row["accepted_unique"])
            self.assertTrue(result["insufficient_evidence"])

    def test_exhausted_and_quota(self):
        for row in ({**self.row(a=2), "scope_exhausted": True}, self.row(a=10)):
            result = estimate(row)
            self.assertEqual(result["expected_raw"], row["accepted_unique"])
            self.assertEqual(result["conservative_raw"], row["accepted_unique"])

    def test_multi_issue_pr_uses_successful_pr_count(self):
        result = estimate(self.row(a=4, n=10, k=1))
        expected = predictive(10, 1, 4, 10)
        self.assertAlmostEqual(result["expected_raw"], expected["mean"])
        self.assertLess(result["expected_raw"], predictive(10, 4, 4, 10)["mean"])

    def test_invalid_evidence(self):
        for args in ((1, 2, 1, 10), (10, 1, 11, 10), (10, 1, 1, -1)):
            with self.assertRaises(ValueError):
                predictive(*args)

    def test_rank_stable_numeric_tie_break(self):
        values = rank([self.row(10), self.row(2)])
        self.assertEqual([v["repo_id"] for v in values], ["2", "10"])
        self.assertEqual(values, rank(list(reversed([self.row(10), self.row(2)]))))

    def test_dimensionless_cost_is_invariant_to_size_units(self):
        rows = [self.row(1, size=100), self.row(2, size=800)]
        first, second = rank(rows), rank([{**r, "size_kb": r["size_kb"]*1000} for r in rows])
        self.assertEqual([r["repo_id"] for r in first], [r["repo_id"] for r in second])
        for before, after in zip(first, second):
            self.assertAlmostEqual(before["score"], after["score"])

    def test_partial_and_old_pilot_not_eligible(self):
        values = rank([self.row(1, a=10, status="PARTIAL"), self.row(2, a=10, status="ALREADY_PROCESSED")])
        self.assertTrue(all(not r["pilot_eligible"] for r in values))


if __name__ == "__main__":
    unittest.main()
