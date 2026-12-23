"""Minimal reader for final_data. Observations and teacher labels stay separate."""
from pathlib import Path
import json

import numpy as np
import pyarrow.compute as pc
import pyarrow.parquet as pq


class NavigationData:
    def __init__(self, root=None, *, family="qualified"):
        self.root = Path(root) if root else Path(__file__).resolve().parent
        if family not in {"strict", "provisional", "qualified"}:
            raise ValueError("family must be strict or provisional")
        self.family = "provisional" if family == "qualified" else family
        self.views = json.loads((self.root / "derived/training_views.json").read_text(encoding="utf-8"))
        with (self.root / "raw/issues.jsonl").open(encoding="utf-8") as stream:
            self.issues = {r["issue_id"]: r for r in map(json.loads, stream)}
        p = self.root / "raw/row_group_index.json"
        self.row_groups = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def issue_ids(self, split="train", cohort="D123-full"):
        value = self.views["families"][self.family][split][cohort]
        if not isinstance(value, list):
            raise ValueError("This cohort requires new rollouts; inspect training_views.json")
        return list(value)

    def iter_decisions(self, split="train", cohort="D123-full", *, include_teacher=False):
        ids = set(self.issue_ids(split, cohort))
        teachers = {}
        if include_teacher:
            for batch in pq.ParquetFile(self.root / "teacher/action_labels.parquet").iter_batches(batch_size=2048):
                for row in batch.to_pylist():
                    if row["issue_id"] in ids:
                        teachers[row["state_id"]] = row
        names = ["entry_decisions", "next_hop_decisions"]
        if cohort == "D123-aux" and split == "train":
            names.append("auxiliary_decisions")
        for name in names:
            for batch in pq.ParquetFile(self.root / f"derived/{name}.parquet").iter_batches(batch_size=1024):
                for row in batch.to_pylist():
                    if row["issue_id"] not in ids:
                        continue
                    observation = json.loads(row["observation_json"])
                    if include_teacher:
                        t = teachers[row["state_id"]]
                        teacher = dict(t)
                        teacher["labels"] = json.loads(teacher.pop("labels_json"))
                        yield observation, teacher
                    else:
                        yield observation

    def problem(self, issue_id):
        """Environment inputs; the policy must observe only its expanded local graph."""
        issue = dict(self.issues[issue_id])
        graph_id = issue["graph_id"]
        def select(name, field, value):
            if name in self.row_groups:
                f = pq.ParquetFile(self.root / name)
                table = f.read_row_groups(self.row_groups[name].get(value, []))
                return table.filter(pc.equal(table[field], value)).to_pylist()
            return pq.read_table(self.root / name, filters=[(field, "=", value)]).to_pylist()
        functions = select("raw/functions.parquet", "graph_id", graph_id)
        edges = select("raw/graph_edges.parquet", "graph_id", graph_id)
        ranking = select("raw/retrieval_rankings.parquet", "issue_id", issue_id)
        return dict(issue=issue, functions=functions, edges=edges, ranking=ranking)

    def embeddings(self):
        """Indices are nullable. Missing vectors must be encoded before embedding-based training."""
        return {name: np.load(self.root / f"embeddings/{name}.npy", mmap_mode="r") for name in ("issue", "function")}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--family", choices=["strict", "provisional", "qualified"], default="qualified")
    args = parser.parse_args()
    data = NavigationData(args.root, family=args.family)
    print(json.dumps({s: len(data.issue_ids(s)) for s in ("train", "val", "test")}, indent=2))
