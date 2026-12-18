import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "collect"))
from build_benchmark_exclusions import BENCHMARKS, resolve_identities
from navigation_exclusions import require_resolved


class BenchmarkIdentityRefreshTests(unittest.TestCase):
    def setUp(self):
        self.name = "standard-labs/real-intent"
        self.rid = 815650150
        self.manifest = {
            "policy": "fail_closed_repository_level_exclusion",
            "sources": [{"dataset": d, "revision": "pinned", "rows": 1, "repositories": 1}
                        for d in BENCHMARKS],
            "excluded_repos": [self.name],
        }
        self.prior = {**self.manifest, "identities_resolved": True,
                      "excluded_repo_ids": [str(self.rid)],
                      "repository_identities": [{"id": self.rid, "full_name": self.name, "aliases": [self.name]}]}

    @staticmethod
    def unavailable(code):
        def request(path, token):
            raise RuntimeError(f"GitHub API {code}: {path}")
        return request

    def test_unavailable_known_id_retained(self):
        for code in (404, 410):
            out = resolve_identities(self.manifest, self.unavailable(code), [self.prior])
            require_resolved(out)
            self.assertEqual(out["excluded_repo_ids"], [str(self.rid)])
            self.assertEqual(out["unavailable_previously_resolved"][0]["name"], self.name)

    def test_unavailable_unknown_id_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "404"):
            resolve_identities(self.manifest, self.unavailable(404))

    def test_other_errors_still_fail(self):
        for code in (401, 403, 429, 500):
            with self.assertRaisesRegex(RuntimeError, str(code)):
                resolve_identities(self.manifest, self.unavailable(code), [self.prior])

    def test_live_identity_takes_precedence(self):
        out = resolve_identities(self.manifest, lambda path, token: {
            "id": 42, "full_name": self.name}, [self.prior])
        self.assertEqual(out["excluded_repo_ids"], ["42"])
        self.assertEqual(out["unavailable_previously_resolved"], [])

    def test_unresolved_prior_fails_closed(self):
        with self.assertRaises(ValueError):
            resolve_identities(self.manifest, self.unavailable(404),
                               [{**self.prior, "identities_resolved": False}])


if __name__ == "__main__":
    unittest.main()
