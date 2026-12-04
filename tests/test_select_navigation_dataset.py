import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "collect"))
from select_navigation_dataset import eligible, select, write, decision_rows


class SelectionTests(unittest.TestCase):
    def fixture(self):
        r = {"instance_id": "i", "base_commit": "sha", "target": "T", "case": "case1_direct", "target_rank": 3, "repo": "owner/repo", "repo_id": 1, "issue_number": 2, "issue_url": "https://github.com/owner/repo/issues/2", "enumeration_complete": True}
        p = {**{k: r[k] for k in ("instance_id", "base_commit", "target", "case")}, "path_id": "p", "nodes": ["A", "T"], "hops": 1, "entry_rank": 1, "target_rank": 3, "production_path": True, "oracle_only": False, "function_links": ["a", "t"]}
        return r, p, {"A": 1, "N": 2, "T": 3}, {("A", "T"), ("A", "N")}

    def test_one_hop_and_rank(self):
        r, p, ranks, edges = self.fixture()
        self.assertTrue(eligible(p, r, ranks, edges))
        self.assertFalse(eligible(p, r, ranks, edges, min_hops=2))
        self.assertFalse(eligible({**p, "entry_rank": 3}, r, ranks, edges))
        self.assertFalse(eligible({**p, "oracle_only": True}, r, ranks, edges))
        self.assertFalse(eligible(p, r, ranks, set()))
        self.assertFalse(eligible({**p, "nodes": ["A", "A", "T"], "hops": 2}, r, ranks, edges))

    def test_case2(self):
        r, p, ranks, edges = self.fixture()
        r.update(case="case2_forward", target_rank=20)
        p.update(case="case2_forward", target_rank=20)
        ranks["T"] = 20
        self.assertTrue(eligible(p, r, ranks, edges))
        self.assertFalse(eligible({**p, "case": "case3_no_topk_path"}, r, ranks, edges))

    def test_copy_and_label(self):
        r, p, ranks, edges = self.fixture()
        with tempfile.TemporaryDirectory() as tmp:
            raw, selected = Path(tmp)/"raw", Path(tmp)/"selected"
            repo = raw/"repos"/"owner__repo"
            d = repo/"issues"/"i"
            write(raw/"exclusions.json", {"policy": "fail_closed_repository_level_exclusion", "excluded_repos": ["benchmark/repo"]})
            write(d/"result.json", r)
            write(d/"ranking.json", [["A", .9], ["N", .8], ["T", .7]])
            write(d/"graph.json", {"edges": [{"source": a, "target": b} for a,b in edges]})
            write(d/"issue.json", {"query": "bug"})
            with gzip.open(d/"paths.jsonl.gz", "wt") as f:
                f.write(json.dumps(p)+"\n")
            archive = repo/"snapshots"/"sha.tar.gz"
            archive.parent.mkdir()
            archive.write_bytes(b"snapshot")
            write(d/"snapshot.json", {"file": archive.name, "commit": "sha", "sha256": hashlib.sha256(b"snapshot").hexdigest()})
            original = {str(x.relative_to(raw)): x.read_bytes() for x in raw.rglob("*") if x.is_file()}
            s = select(raw, selected)
            self.assertEqual(s["selected_unique_issues"], 1)
            self.assertEqual(s["informative_training_issues"], 1)
            self.assertEqual(s["canonical_hop_distribution"], {1: 1})
            self.assertEqual(original, {str(x.relative_to(raw)): x.read_bytes() for x in raw.rglob("*") if x.is_file()})
            self.assertTrue((selected/d.relative_to(raw)/"selected_teacher_labels.json").exists())
            self.assertTrue((selected/archive.relative_to(raw)).exists())
            with self.assertRaises(ValueError):
                select(raw, selected)
            with self.assertRaises(ValueError):
                select(raw, raw/"bad")


if __name__ == "__main__":
    unittest.main()
