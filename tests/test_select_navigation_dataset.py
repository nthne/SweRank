import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/collect"))
from navigation_resume import read, write
from select_navigation_dataset import select, eligible
from navigation_fixtures import shard, issue, partial


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name); self.raw = shard(self.base / "raw")

    def test_one_hop_materialization_labels_and_raw_immutability(self):
        row, d = issue(self.raw); partial(self.raw, [row])
        before = {str(p):p.read_bytes() for p in self.raw.rglob("*") if p.is_file()}
        result = select(self.raw, self.base / "selected")
        self.assertEqual((result["selected_unique_issues"], result["informative_training_issues"]), (1, 1))
        self.assertEqual(result["canonical_hop_distribution"], {1: 1})
        self.assertEqual(before, {str(p):p.read_bytes() for p in self.raw.rglob("*") if p.is_file()})
        dest = self.base / "selected" / d.relative_to(self.raw)
        self.assertTrue((dest / "selected_teacher_labels.json").exists())
        self.assertNotIn("target", read(dest / "selected_decision_features.json")[0])
        with self.assertRaises(ValueError):select(self.raw, self.base / "selected")

    def test_case2_and_top1(self):
        issue(self.raw, 1, rank=12); issue(self.raw, 2, rank=1)
        result = select(self.raw, self.base / "selected")
        self.assertEqual(result["case_distribution"], {"case2_forward": 1})

    def test_corrupt_input_never_publishes_partial_selection(self):
        issue(self.raw); _, d = issue(self.raw, 2)
        (d / "paths.jsonl.gz").write_bytes(b"broken")
        with self.assertRaises(ValueError):select(self.raw, self.base / "selected")
        self.assertFalse((self.base / "selected").exists())
        self.assertTrue((self.base / "selected.selection_errors.json").exists())

    def test_false_enumeration_claim_rejected(self):
        row, d = issue(self.raw)
        with gzip.open(d / "paths.jsonl.gz", "rt") as f:paths = [json.loads(l) for l in f]
        paths = paths[:1]
        with gzip.open(d / "paths.jsonl.gz", "wt") as f:f.write(json.dumps(paths[0]) + "\n")
        result = read(d / "result.json"); result.update(raw_paths=1, hop_counts={str(paths[0]["hops"]): 1})
        write(d / "result.json", result)
        with self.assertRaisesRegex(ValueError, "integrity"):select(self.raw, self.base / "selected")

    def test_test_only_node_cannot_be_selected(self):
        row, d = issue(self.raw)
        graph = read(d / "graph.json"); graph["nodes"][0]["path"] = "tests/test_x.py"
        write(d / "graph.json", graph)
        with self.assertRaises(ValueError):select(self.raw, self.base / "selected")

    def test_snapshot_checksum_or_sha_errors_do_not_publish(self):
        row, d = issue(self.raw)
        snap = read(d / "snapshot.json"); snap["commit"] = "wrong-sha"
        write(d / "snapshot.json", snap)
        with self.assertRaises(ValueError):select(self.raw, self.base / "selected")
        self.assertFalse((self.base / "selected").exists())

    def test_all_eligible_nonshortest_paths_are_preserved(self):
        from master_navigation_v2 import analyze
        from types import SimpleNamespace
        row, d = issue(self.raw)
        graph = read(d / "graph.json")
        graph["edges"].append({"source":"N","target":"T"})
        write(d / "graph.json", graph)
        symbols = {n["id"]:SimpleNamespace(path=n["path"],start_line=1,end_line=2) for n in graph["nodes"]}
        paths = []
        result = analyze("T",symbols,graph["edges"],read(d/"ranking.json"),emit=paths.append,instance_id=row["instance_id"],repo=row["repo"],sha=row["base_commit"])
        write(d / "result.json", {**row,**result,"model_max_tokens":2048})
        with gzip.open(d / "paths.jsonl.gz","wt",encoding="utf8") as f:f.writelines(json.dumps(p)+"\n" for p in paths)
        selected = self.base / "selected"
        result = select(self.raw, selected)
        self.assertEqual(result["selected_paths"],3)
        canonical = json.loads((selected/"canonical_paths.jsonl").read_text().strip())
        self.assertEqual(canonical["nodes"],["A","T"])

    def test_hop_entry_and_cycle_boundaries(self):
        row, d = issue(self.raw)
        result = read(d / "result.json")
        with gzip.open(d/"paths.jsonl.gz","rt") as f:
            p = next(p for p in map(json.loads,f) if p["hops"]==1)
        ranks = {n:i+1 for i,(n,_) in enumerate(read(d/"ranking.json"))}
        edges = {("A","T")}
        for changed in ({"hops":0,"nodes":["T"]}, {"hops":5}, {"entry_rank":11}, {"nodes":["A","A","T"],"hops":2}):
            self.assertFalse(eligible({**p,**changed},result,ranks,edges))
