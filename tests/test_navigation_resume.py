import copy
import gzip
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "collect"))
from navigation_resume import write, read, merge, validate_result, candidate_digest, selected_rows, restore_plan
from navigation_preflight import validate
from master_navigation_v2 import analyze, repo_collect, encode_cached, MODEL, config_for
from run_navigation_chunk import run
from navigation_progress import Progress, snapshot
from watch_navigation_run import progress_from_artifacts, observe


class ResumeTests(unittest.TestCase):
    def test_screened_resume_preserves_api_cache_and_provenance(self):
        source = self.source("screened", [1]); rd = source/"shard/repos/x__y"
        marker = {"schema": "screened-pilot-handoff-v1", "repo_id": "1", "input_digest": "frozen"}
        write(rd/"screening_handoff.json", marker)
        write(rd/"api_cache/response.json", {"data": "immutable"})
        write(rd/"pilot_api_attempts.json", {"http_attempts_total": 12})
        out = self.root/"out"
        merge([source], out, self.config, self.repos, set())
        self.assertEqual(read(out/"repos/x__y/screening_handoff.json"), marker)
        self.assertEqual((out/"repos/x__y/api_cache/response.json").read_bytes(), (rd/"api_cache/response.json").read_bytes())
        self.assertEqual(read(out/"screening_handoff.json")["input_digest"], "frozen")
        self.assertEqual(read(out/"repos/x__y/pilot_api_attempts.json")["http_attempts_total"], 12)

    def test_heartbeat_does_not_reload_large_pr_audit_payloads(self):
        source=self.source("source",[1]);root=source/"shard"
        (root/"repos/x__y/pr_audit.jsonl").write_text("uncommitted audit payload\n")
        original=Path.open
        def open_without_audit(path,*args,**kwargs):
            if path.name=="pr_audit.jsonl":raise AssertionError("heartbeat must not parse PR audit")
            return original(path,*args,**kwargs)
        with patch.object(Path,"open",new=open_without_audit):
            self.assertEqual(snapshot(root)["evaluated_unique"],1)

    def test_heartbeat_reuses_validation_for_stale_audit_rows(self):
        source=self.source("source",[1]);root=source/"shard";repo=root/"repos/x__y"
        checkpoint=read(repo/"collection_progress.json")
        checkpoint["rows"][0]={**checkpoint["rows"][0],"query":"stale collection text"}
        write(repo/"collection_progress.json",checkpoint)
        with patch("navigation_progress.validate_result",wraps=validate_result) as validate:
            first=snapshot(root);second=snapshot(root)
        self.assertEqual((first["evaluated_unique"],second["evaluated_unique"]),(1,1))
        self.assertEqual(validate.call_count,1)

    def test_preserves_cumulative_backlog_for_identical_frozen_shard(self):
        source=self.source("source",[1])
        state={"scope":"evaluation_backlog","raw_identity_digest":"digest","initial_instances":["1"],"backlog_initial":1}
        write(source/"shard/backlog_status.json",state)
        merge([source],self.root/"out",self.config,self.repos,set())
        self.assertEqual(read(self.root/"out/backlog_status.json"),state)

    def test_different_candidate_batch_does_not_inherit_backlog_counters(self):
        source=self.source("source",[1])
        write(source/"shard/backlog_status.json",{"scope":"evaluation_backlog","backlog_initial":99})
        (source/"input/candidates.txt").write_text("x/y\nz/t\n")
        merge([source],self.root/"out",self.config,self.repos,set(),repartition=True)
        self.assertFalse((self.root/"out/backlog_status.json").exists())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repos = self.root / "candidates.txt"
        self.repos.write_text(" # comment\nX/Y\nx/y\n", encoding="utf8")
        self.config = dict(schema="master-v2", model=MODEL, model_revision="revision", embedding_max_tokens=2048,
                           raw_depth=8, shard_count=1, shard_index=0, max_prs=200, max_issues_per_repo=100,
                           pr_pages=20, min_stars=100, max_size_kb=150000, max_functions=15000, path_safety_limit=0)

    def source(self, name, issues):
        s = self.root / name
        write(s / "shard/config.json", self.config)
        (s / "input").mkdir()
        shutil.copy2(self.repos, s / "input/candidates.txt")
        (s / "input/model_revision.txt").write_text("revision")
        rd = s / "shard/repos/x__y"
        write(rd / "repository.json", {"full_name": "x/y", "id": 1})
        rows = [self.issue(rd, num) for num in issues]
        write(rd / "collection_progress.json", {"repo":"x/y", "rows":rows, "processed_prs":issues,
                                                "prs_inspected":len(issues), "rejections":{}})
        return s

    def test_audit_append_recovers_rows_before_checkpoint_commit(self):
        source=self.source("source", [])
        rd=source / "shard/repos/x__y"
        row=self.issue(rd, 9)
        shutil.rmtree(rd / "issues/9")
        (rd / "pr_audit.jsonl").write_text(json.dumps({"pr_number":9,"status":"accepted_proxy","rows":[row]})+"\n",encoding="utf8")
        merge([source],self.root / "out",self.config,self.repos,set())
        c=read(self.root / "out/repos/x__y/collection_progress.json")
        self.assertEqual(c["rows"],[row]);self.assertEqual(c["processed_prs"],[9])

    def issue(self, rd, num):
        row = dict(instance_id=str(num), repo="x/y", repo_id=1, issue_number=num, pr_number=num,
                   base_commit="abc", target="T", pr_merged_at="2020-01-01", issue_url="issue", pr_url="pr")
        d = rd / "issues" / str(num)
        write(d / "issue.json", row)
        symbols = {n: SimpleNamespace(path="src/f.py", start_line=1, end_line=2) for n in "ABT"}
        edges = [{"source":"A", "target":"B"}, {"source":"B", "target":"T"}]
        ranking = [(n, 1-i/10) for i,n in enumerate("ABT")]
        paths = []
        r = analyze("T", symbols, edges, ranking, emit=paths.append, instance_id=str(num), repo="x/y", sha="abc")
        write(d / "result.json", {**row, **r, "model_max_tokens":2048, "nodes":3, "edges":2})
        write(d / "graph.json", {"nodes":[{"id":n} for n in "ABT"], "edges":edges})
        write(d / "ranking.json", ranking)
        write(d / "file_ranking.json", [["src/f.py",1]])
        write(d / "decision_features.json", [{"state_id":str(i)} for i in range(2)])
        write(d / "teacher_labels.json", [{"state_id":str(i)} for i in range(2)])
        with gzip.open(d / "paths.jsonl.gz", "wt", encoding="utf8") as f:
            for p in paths:f.write(json.dumps(p)+"\n")
        archive = rd / "snapshots/abc.tar.gz"
        archive.parent.mkdir(exist_ok=True)
        archive.write_bytes(b"snapshot")
        write(d / "snapshot.json", {"file":archive.name, "sha256":hashlib.sha256(archive.read_bytes()).hexdigest(),
                                    "commit":"abc", "bytes":archive.stat().st_size})
        return row

    def test_union_overlap_orphans_and_corrupt_newer_fallback(self):
        new, old = self.source("new", [1,2]), self.source("old", [1,3])
        (new / "shard/repos/x__y/issues/1/paths.jsonl.gz").write_bytes(b"broken")
        # A committed issue absent from its collection row must remain counted and resumable.
        self.issue(old / "shard/repos/x__y", 4)
        out = self.root / "out"
        merge([new,old],out,self.config,self.repos,set())
        c = read(out / "repos/x__y/collection_progress.json")
        self.assertEqual({r["issue_number"] for r in c["rows"]}, {1,2,3,4})
        self.assertEqual(c["processed_prs"], [1,2,3])
        self.assertEqual(len(list(out.glob("repos/*/issues/*/result.json"))),4)
        self.assertTrue(all(validate_result(p)[0] for p in out.glob("repos/*/issues/*")))
        self.assertFalse((out / "repos/x__y/complete.json").exists())

    def test_incompatible_and_excluded(self):
        source = self.source("source", [1])
        for field,value in (("embedding_max_tokens",8192),("model_revision","other"),("shard_index",1),("raw_depth",7)):
            cfg = {**self.config, field:value}
            write(source / "shard/config.json",cfg)
            out = self.root / field
            merge([source],out,self.config,self.repos,set())
            self.assertFalse(list(out.glob("repos/*/issues/*/result.json")))
        write(source / "shard/config.json",self.config)
        merge([source],self.root / "excluded",self.config,self.repos,{"x/y"})
        self.assertFalse(list((self.root / "excluded").glob("repos/*")))
        (source / "input/candidates.txt").write_text("different/repo")
        merge([source],self.root / "wrong_candidates",self.config,self.repos,set())
        self.assertFalse(list((self.root / "wrong_candidates").glob("repos/*")))

    def test_reshuffled_candidates_map_original_shards_without_recomputing(self):
        source=self.source("source", [1])
        config={**self.config,"shard_count":2,"shard_index":0}
        write(source / "shard/config.json",config)
        self.repos.write_text("a/a\nx/y\n",encoding="utf8")
        expected={**config,"shard_index":1}
        self.assertEqual(restore_plan(source / "input/candidates.txt",self.repos,1,2),[0])
        merge([source],self.root / "mapped",expected,self.repos,set(),True)
        self.assertTrue(validate_result(self.root / "mapped/repos/x__y/issues/1")[0])
        write(source / "shard/config.json",{**config,"shard_index":1})
        with self.assertRaisesRegex(ValueError,"original source shard"):
            merge([source],self.root / "wrong_shard",expected,self.repos,set(),True)

    def test_validation_rejects_corruption(self):
        source = self.source("source", [1])
        d = source / "shard/repos/x__y/issues/1"
        self.assertTrue(validate_result(d)[0])
        for filename in ("ranking.json","teacher_labels.json"):
            data=(d / filename).read_bytes(); (d / filename).unlink()
            self.assertFalse(validate_result(d)[0]); (d / filename).write_bytes(data)
        r=read(d / "result.json"); write(d / "result.json",{**r,"raw_paths":999})
        self.assertFalse(validate_result(d)[0]); write(d / "result.json",r)
        (source / "shard/repos/x__y/snapshots/abc.tar.gz").write_bytes(b"bad")
        self.assertFalse(validate_result(d)[0])

    def test_pr_resume_uses_frozen_page_without_api_refetch(self):
        root=self.root / "repo"
        write(root / "collection_progress.json", {"rows":[{"instance_id":"saved"}], "processed_prs":[7],
                                                 "prs_inspected":1,"rejections":{}})
        pr={"number":7,"body":"fixes #1","merged_at":"yes"}
        meta={"full_name":"x/y","id":1,"language":"Python","has_issues":True,"stargazers_count":500}
        a=SimpleNamespace(min_stars=100,max_size_kb=150000,pr_pages=20,max_prs=200,max_issues_per_repo=100)
        with patch.dict(os.environ,{"GITHUB_TOKEN":"test-only"}), patch("master_navigation_v2.api",side_effect=[meta,[pr]]) as api:
            rows,_=repo_collect("x/y",a,set(),root)
            self.assertEqual(rows,[{"instance_id":"saved"}]);self.assertEqual(api.call_count,2)
        with patch.dict(os.environ,{"GITHUB_TOKEN":"test-only"}), patch("master_navigation_v2.api",return_value=meta) as api:
            rows,_=repo_collect("x/y",a,set(),root)
            self.assertEqual(api.call_count,1);self.assertEqual(rows,[{"instance_id":"saved"}])

    def test_exact_embedding_cache_invalidation_and_corrupt_record(self):
        import numpy as np
        model=SimpleNamespace(max_seq_length=2048,prompts={"query":"query: "})
        def encode(model,texts,prompt_name=None):return np.asarray([[len(t),1] for t in texts],dtype=np.float32)
        with patch("master_navigation_v2.encode_bounded",side_effect=encode) as enc:
            one=encode_cached(model,["same","other"],self.root / "cache","r1")
            two=encode_cached(model,["same","other"],self.root / "cache","r1")
            np.testing.assert_array_equal(one,two);self.assertEqual(enc.call_count,1)
            encode_cached(model,["same"],self.root / "cache","r2")
            encode_cached(model,["same"],self.root / "cache","r1","query")
            model.max_seq_length=8192
            encode_cached(model,["same"],self.root / "cache","r1")
            self.assertEqual(enc.call_count,4)
        import sqlite3
        db=sqlite3.connect(self.root / "cache/vectors.sqlite3")
        with db:db.execute("UPDATE vectors SET data=?",(b"bad",))
        db.close()
        with patch("master_navigation_v2.encode_bounded",side_effect=encode) as enc:
            encode_cached(model,["same"],self.root / "cache","r1");self.assertEqual(enc.call_count,1)

    def test_preflight_never_falls_back_or_exposes_token(self):
        with self.assertRaises(ValueError):validate("")
        def opener(request,timeout):return BytesIO(json.dumps({"resources":{"core":{"limit":5000,"remaining":4900,"reset":123}}}).encode())
        self.assertEqual(validate("private-value",opener),{"limit":5000,"remaining":4900,"reset":123})
        def low(request,timeout):return BytesIO(b'{"resources":{"core":{"limit":1000,"remaining":999,"reset":123}}}')
        with self.assertRaisesRegex(ValueError,"less than 5000"):validate("private-value",low)

    def test_timeout_retains_checkpoint_and_failure_is_visible(self):
        out=self.root / "out"
        write(out / "checkpoint.json",{"saved":True})
        run([sys.executable,"-c","import time; time.sleep(5)"],out,0.1)
        self.assertTrue(read(out / "checkpoint.json")["saved"])
        self.assertEqual(read(out / "shard_timeout.json")["status"],"incomplete_time_budget")
        with self.assertRaises(SystemExit):run([sys.executable,"-c","raise SystemExit(2)"],out,10)
        self.assertEqual(read(out / "shard_failed.json")["exit_code"],2)

    def test_isolated_replay_preserves_original_results(self):
        from navigation_smoke import replay
        source=self.source("source",[1]) / "shard"
        write(source / "config.json",{**self.config,"repos_file":str(self.repos)})
        write(source / "exclusions.json",{})
        original=(source / "repos/x__y/issues/1/result.json").read_bytes()
        def complete(command,output,seconds):
            self.assertIn("--replay-instance",command)
            shutil.copytree(source / "repos/x__y/issues",output / "repos/x__y/issues",dirs_exist_ok=True)
            shutil.copytree(source / "repos/x__y/snapshots",output / "repos/x__y/snapshots",dirs_exist_ok=True)
        with patch("navigation_smoke.run",side_effect=complete):
            replay(source,self.root / "replay",10)
        self.assertEqual(read(source / "smoke_validation.json")["status"],"passed")
        self.assertEqual((source / "repos/x__y/issues/1/result.json").read_bytes(),original)

    def test_progress_counts_unique_issues_and_keeps_embedding_checkpoint(self):
        root=self.source("source",[1,2]) / "shard"
        write(root / "repos/x__y/issues/1/restored.json",{"source":"old"})
        progress=Progress(root,3)
        progress.update("embedding",repo="x/y",embedding={"new_completed":16,"new_total":40,"cache_hits":20})
        state=snapshot(root)
        self.assertEqual(state["evaluated_unique"],2)
        self.assertEqual(state["restored_unique"],1)
        self.assertEqual(state["new_unique"],1)
        self.assertEqual(state["accepted_unique"],2)
        self.assertEqual(state["embedding"]["new_completed"],16)
        self.assertEqual(state["shard"],3)
        progress.update("ranking")
        self.assertNotIn("embedding",read(root / "progress.json"))

    def test_watcher_merges_latest_heartbeats_without_resetting_other_shards(self):
        artifacts=[{"name":"progress-s2-e12-n3-m2-r9-a20-b16-z32-gembedding-t200", "id":2,"created_at":"now"},
                   {"name":"progress-s2-e10-n1-m1-r9-a18-b0-z32-gembedding-t100", "id":1,"created_at":"old"}]
        state=progress_from_artifacts(artifacts,{"0":{"epoch":50,"evaluated_unique":4}})
        self.assertEqual(state["2"]["evaluated_unique"],12)
        self.assertEqual(state["2"]["embedding_completed"],16)
        self.assertEqual(state["0"]["evaluated_unique"],4)
        jobs=[{"id":1,"name":"crawl (2)","status":"in_progress","conclusion":None,"steps":[]},
              {"id":2,"name":"aggregate","status":"queued","conclusion":None,"steps":None}]
        with patch("watch_navigation_run.fetch",side_effect=[{"jobs":jobs},{"artifacts":artifacts}]):
            self.assertFalse(observe("nthne/SweRank",123,self.root / "tracking"))
        observed=read(self.root / "tracking/latest.json")
        self.assertEqual(observed["counts"]["running"],1)
        self.assertEqual(observed["metrics_shards_observed"],1)
        self.assertEqual(observed["totals_observed"]["new_unique"],3)


if __name__ == "__main__":
    unittest.main()
