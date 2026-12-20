"""Regression tests for scratch cleanup and preservation of archive protocol."""
import stat
import base64
import requests
import os
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src/collect"))
sys.path.insert(0,str(ROOT/"server_crawl_5000"))
from school_stream_control import remove_scratch
from navigation_resume import read, write
from run_streaming import (adopt, cleanup_upgrade_compatible, CLEANUP_PREDECESSOR,
                           LEDGER_PREDECESSOR, UPLOAD_PREDECESSOR, UPLOAD_FILES, NETWORK_PREDECESSOR,
                           PR_GATE_PREDECESSOR, PR_GATE_FILES)
from sync_results import digest, save
from offload import Remote, BRANCH, completed
from master_navigation_v2 import repo_collect

class CleanupTests(unittest.TestCase):
    def test_readonly_git_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"checkout"
            pack=root/".git/objects/pack/pack.idx"
            pack.parent.mkdir(parents=True)
            pack.write_bytes(b"fixture")
            pack.chmod(stat.S_IREAD)
            remove_scratch(root)
            self.assertFalse(root.exists())

    def test_transient_permission_error_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"checkout"
            root.mkdir()
            import shutil
            real=shutil.rmtree
            with patch("school_stream_control.shutil.rmtree",side_effect=[PermissionError("locked"),None]) as rm, patch("school_stream_control.time.sleep"):
                remove_scratch(root)
                self.assertEqual(rm.call_count,2)
            real(root)

    def test_persistent_permission_error_is_not_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"checkout"
            root.mkdir()
            with patch("school_stream_control.shutil.rmtree",side_effect=PermissionError("locked")), patch("school_stream_control.time.sleep"):
                with self.assertRaises(PermissionError):
                    remove_scratch(root,attempts=2)
            self.assertTrue(root.exists())

    def test_maintenance_preserves_original_archive_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            old={"source_commit":"old","input":{"collector_sha256":"oldhash"}}
            current={"source_commit":"new","input":{"collector_sha256":"newhash"}}
            marker=root/"streaming_protocol.json"
            write(marker,old)
            with patch("run_streaming.cleanup_upgrade_compatible",return_value=True):
                self.assertEqual(adopt(root,current,True),old)
                self.assertFalse((root/"streaming_maintenance.json").exists())
                self.assertEqual(adopt(root,current),old)
            self.assertEqual(read(marker),old)
            self.assertEqual(read(root/"streaming_maintenance.json")["execution_commit"],"new")
            with patch("run_streaming.cleanup_upgrade_compatible",return_value=False):
                with self.assertRaises(ValueError):
                    adopt(root,current)

class AtomicReceiptTests(unittest.TestCase):
    def test_replace_retries_without_touching_old_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"offload_ledger.json"
            path.write_text('{"old":true}',encoding="utf8")
            stale=path.with_suffix(".json.tmp")
            stale.write_text("stale",encoding="utf8")
            real=os.replace
            calls=[]
            def flaky(source,dest):
                calls.append(source)
                self.assertEqual(json.loads(path.read_text()),{"old":True})
                if len(calls)<3:
                    raise PermissionError("sharing violation")
                return real(source,dest)
            with patch("sync_results.os.replace",side_effect=flaky), patch("sync_results.time.sleep"):
                save(path,{"new":True})
            self.assertEqual(len(calls),3)
            self.assertEqual(read(path),{"new":True})
            self.assertEqual(stale.read_text(),"stale")

    def test_locked_destination_keeps_previous_and_staged_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"offload_ledger.json"
            path.write_text('{"old":true}',encoding="utf8")
            with patch("sync_results.os.replace",side_effect=PermissionError("locked")), patch("sync_results.time.sleep"):
                with self.assertRaises(PermissionError):
                    save(path,{"new":True})
            self.assertEqual(read(path),{"old":True})
            staged=list(path.parent.glob(path.name+".*.tmp"))
            self.assertEqual(len(staged),1)
            self.assertEqual(read(staged[0]),{"new":True})

class UploadMaintenanceTests(unittest.TestCase):
    def test_upload_fix_preserves_all_prior_frozen_protocols(self):
        current={"source_commit":"new","input":{"collector_sha256":"newhash"}}
        for origin in (CLEANUP_PREDECESSOR,LEDGER_PREDECESSOR,UPLOAD_PREDECESSOR):
            old={"source_commit":origin,"input":{"collector_sha256":"oldhash"}}
            with patch("run_streaming.git",side_effect=[UPLOAD_PREDECESSOR,"\n".join(sorted(UPLOAD_FILES))]), \
                 patch("run_streaming.subprocess.run",return_value=Mock(returncode=0)), \
                 patch("run_streaming.source_hash",return_value="oldhash"):
                self.assertTrue(cleanup_upgrade_compatible(old,current))

    def test_network_fix_preserves_all_prior_frozen_protocols(self):
        current={"source_commit":"new","input":{"collector_sha256":"newhash"}}
        for origin in (CLEANUP_PREDECESSOR,LEDGER_PREDECESSOR,UPLOAD_PREDECESSOR,NETWORK_PREDECESSOR):
            old={"source_commit":origin,"input":{"collector_sha256":"oldhash"}}
            with patch("run_streaming.git",side_effect=[NETWORK_PREDECESSOR,"\n".join(sorted(UPLOAD_FILES))]), \
                 patch("run_streaming.subprocess.run",return_value=Mock(returncode=0)), \
                 patch("run_streaming.source_hash",return_value="oldhash"):
                self.assertTrue(cleanup_upgrade_compatible(old,current))

    def test_upload_fix_rejects_unrelated_changes(self):
        old={"source_commit":CLEANUP_PREDECESSOR,"input":{"collector_sha256":"oldhash"}}
        current={"source_commit":"new","input":{"collector_sha256":"newhash"}}
        with patch("run_streaming.git",side_effect=[UPLOAD_PREDECESSOR,"\n".join(sorted(UPLOAD_FILES|{"repositories.txt"}))]):
            self.assertFalse(cleanup_upgrade_compatible(old,current))

class InterruptedUploadTests(unittest.TestCase):
    def publish_fixture(self, tmp, state="starter", size=134217728, published=False):
        folder=Path(tmp)
        part=folder/"dataset.tar.gz.part00001"
        part.write_bytes(b"complete staged archive")
        (folder/"file_inventory.json").write_text("[]",encoding="utf8")
        (folder/"archive.json").write_text("{}",encoding="utf8")
        manifest={"batch_id":"crawl-test","parts":[{"name":part.name}]}
        release={"id":10,"html_url":"https://github.com/nthne/SweRank/releases/tag/crawl-test",
                 "upload_url":"https://uploads.github.com/repos/nthne/SweRank/releases/10/assets{?name,label}"}
        key="/contents/server_crawl_5000/batches/crawl-test.json"
        assets={part.name:{"id":99,"name":part.name,"state":state,"size":size,"digest":None}}
        metadata={}
        remote=Remote.__new__(Remote)
        remote.root="https://api.github.com/repos/nthne/SweRank"
        remote.session=Mock()
        def lookup(path):
            if path.startswith("/releases/tags/"):return release
            if path==key+"?ref="+BRANCH:return {"content":metadata.get("content","")} if published or metadata else None
            raise AssertionError(path)
        remote.lookup=Mock(side_effect=lookup)
        def delete(url,**kw):
            self.assertEqual(url,remote.root+"/releases/assets/99")
            assets.pop(part.name)
            return Mock()
        remote.session.delete.side_effect=delete
        def call(method,path,**kw):
            if method=="GET" and path.startswith("/releases/10/assets?"):
                return list(assets.values())
            if method=="POST" and path.startswith("https://uploads.github.com/"):
                name=kw["params"]["name"]
                p=folder/name
                self.assertEqual(kw["data"].read(),p.read_bytes())
                a={"id":100+len(assets),"name":name,"state":"uploaded",
                   "size":p.stat().st_size,"digest":"sha256:"+digest(p)}
                assets[name]=a
                return a
            if method=="PUT" and path==key:
                metadata.update(kw["json"])
                return {}
            if method=="GET" and path==key+"?ref="+BRANCH:
                return {"content":metadata["content"]}
            raise AssertionError((method,path))
        remote.call=Mock(side_effect=call)
        remote.ensure_branch=Mock()
        return remote,folder,manifest,part,metadata

    def test_nonzero_starter_is_reuploaded_and_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote,folder,manifest,part,metadata=self.publish_fixture(tmp)
            record=remote.publish(folder,manifest)
            self.assertEqual(record["status"],"READY")
            self.assertEqual(record["assets"][0]["sha256"],digest(part))
            self.assertEqual(json.loads(base64.b64decode(metadata["content"])),record)
            remote.session.delete.assert_called_once()
            self.assertTrue(part.exists())

    def test_starter_in_ready_batch_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote,folder,manifest,part,metadata=self.publish_fixture(tmp,published=True)
            with self.assertRaisesRegex(ValueError,"refusing replacement"):
                remote.publish(folder,manifest)
            remote.session.delete.assert_not_called()
            self.assertTrue(part.exists())

    def test_wrong_size_uploaded_asset_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote,folder,manifest,part,metadata=self.publish_fixture(tmp,state="uploaded")
            with self.assertRaisesRegex(ValueError,"Asset not fully uploaded"):
                remote.publish(folder,manifest)
            remote.session.delete.assert_not_called()
            self.assertTrue(part.exists())

    def test_lost_upload_response_reuses_verified_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote,folder,manifest,part,metadata=self.publish_fixture(tmp)
            original=remote.call.side_effect
            uploads=[]
            def drop_response(method,path,**kw):
                if method=="POST" and path.startswith("https://uploads.github.com/"):
                    uploads.append(kw["params"]["name"])
                    result=original(method,path,**kw)
                    if len(uploads)==1:
                        raise requests.exceptions.SSLError("EOF after committed asset")
                    return result
                return original(method,path,**kw)
            remote.call.side_effect=drop_response
            with patch("offload.time.sleep") as sleep:
                record=remote.publish(folder,manifest)
            self.assertEqual(record["status"],"READY")
            self.assertEqual(uploads.count(part.name),1)
            self.assertEqual(record["assets"][0]["sha256"],digest(part))
            remote.session.delete.assert_called_once()
            sleep.assert_called_once_with(15)

    def test_ssl_failure_leaving_starter_retries_incomplete_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote,folder,manifest,part,metadata=self.publish_fixture(tmp)
            original=remote.call.side_effect
            uploads=[]
            def drop_mid_upload(method,path,**kw):
                if method=="POST" and path.startswith("https://uploads.github.com/"):
                    uploads.append(kw["params"]["name"])
                    result=original(method,path,**kw)
                    if len(uploads)==1:
                        result.update(id=99,state="starter",size=134217728,digest=None)
                        raise requests.exceptions.SSLError("EOF mid-upload")
                    return result
                return original(method,path,**kw)
            remote.call.side_effect=drop_mid_upload
            with patch("offload.time.sleep") as sleep:
                record=remote.publish(folder,manifest)
            self.assertEqual(record["status"],"READY")
            self.assertEqual(uploads.count(part.name),2)
            self.assertEqual(remote.session.delete.call_count,2)
            self.assertEqual(record["assets"][0]["sha256"],digest(part))
            sleep.assert_called_once_with(15)

    def test_persistent_network_failure_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote,folder,manifest,part,metadata=self.publish_fixture(tmp)
            remote.lookup.side_effect=requests.exceptions.SSLError("persistent outage")
            with patch("offload.time.sleep") as sleep:
                with self.assertRaises(requests.exceptions.SSLError):
                    remote.publish(folder,manifest)
            self.assertEqual(remote.lookup.call_count,5)
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[15,30,60,120])
            remote.session.delete.assert_not_called()
            self.assertTrue(part.exists())
            self.assertEqual(metadata,{})

    def test_integrity_failure_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote,folder,manifest,part,metadata=self.publish_fixture(tmp,state="uploaded")
            with patch("offload.time.sleep") as sleep:
                with self.assertRaisesRegex(ValueError,"Asset not fully uploaded"):
                    remote.publish(folder,manifest)
            sleep.assert_not_called()
            remote.session.delete.assert_not_called()

class PullRequestGateTests(unittest.TestCase):
    def metadata(self, **kwargs):
        return dict(id=123,full_name="owner/repo",language="Python",has_issues=True,
                    size=10,stargazers_count=100,**kwargs)

    def args(self):
        return SimpleNamespace(min_stars=100,max_size_kb=150000,pr_pages=20,
                               max_prs=200,max_issues_per_repo=10)

    def test_explicit_disabled_prs_get_audited_zero_issue_completion(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"SWERANK_STREAMING":"1"}):
            runtime=Path(tmp)
            root=runtime/"raw/master-shard-4/repos/owner__repo"
            page_reader=Mock(side_effect=AssertionError("PR endpoint must not be queried"))
            rows,report=repo_collect("owner/repo",self.args(),set(),root,
                                     metadata=self.metadata(has_pull_requests=False),
                                     page_reader=page_reader,token="fixture")
            self.assertEqual(rows,[])
            self.assertEqual(report["status"],"pull_requests_disabled")
            self.assertEqual(report["stop_reason"],"github_metadata_has_pull_requests_false")
            self.assertFalse(report["all_history_complete"])
            self.assertEqual(read(root/"repository.json")["has_pull_requests"],False)
            page_reader.assert_not_called()
            # The raw audit is retained by the normal offload flow, with zero issues.
            write(root/"collection.json",{"rows":rows,"report":report})
            write(root/"complete.json",{**report,"issue_errors":0})
            out=completed(runtime,{"repos":{}},{"owner/repo":"123"})
            self.assertEqual(len(out),1)
            self.assertEqual(out[0]["stats"]["issues"],0)
            self.assertEqual(out[0]["stats"]["evaluated"],0)

    def test_missing_pr_flag_does_not_skip(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"SWERANK_STREAMING":"1"}):
            page_reader=Mock(return_value=[])
            rows,report=repo_collect("owner/repo",self.args(),set(),Path(tmp),
                                     metadata=self.metadata(),page_reader=page_reader,token="fixture")
            self.assertEqual(rows,[])
            self.assertEqual(report["status"],"no_single_root_issue")
            page_reader.assert_called_once()

    def test_existing_partial_checkpoint_is_not_discarded(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"SWERANK_STREAMING":"1"}):
            root=Path(tmp)
            previous={"rows":[],"prs_inspected":3,"processed_prs":[1,2,3]}
            write(root/"collection_progress.json",previous)
            page_reader=Mock(side_effect=RuntimeError("GitHub API 404"))
            with self.assertRaisesRegex(RuntimeError,"GitHub API 404"):
                repo_collect("owner/repo",self.args(),set(),root,
                             metadata=self.metadata(has_pull_requests=False),
                             page_reader=page_reader,token="fixture")
            self.assertEqual(read(root/"collection_progress.json"),previous)
            page_reader.assert_called_once()

    def test_frozen_pr_input_is_not_skipped(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"SWERANK_STREAMING":"1"}):
            page_reader=Mock(side_effect=AssertionError("frozen input should not query PR list"))
            rows,report=repo_collect("owner/repo",self.args(),set(),Path(tmp),
                                     metadata=self.metadata(has_pull_requests=False),
                                     pr_records=[],page_reader=page_reader,token="fixture")
            self.assertEqual(report["status"],"no_single_root_issue")
            page_reader.assert_not_called()

    def test_pr_gate_retains_frozen_archive_protocol(self):
        current={"source_commit":"new","input":{"collector_sha256":"newhash"}}
        for origin in (CLEANUP_PREDECESSOR,LEDGER_PREDECESSOR,UPLOAD_PREDECESSOR,NETWORK_PREDECESSOR,PR_GATE_PREDECESSOR):
            old={"source_commit":origin,"input":{"collector_sha256":"oldhash"}}
            with patch("run_streaming.git",side_effect=[PR_GATE_PREDECESSOR,"\n".join(sorted(PR_GATE_FILES))]), \
                 patch("run_streaming.subprocess.run",return_value=Mock(returncode=0)), \
                 patch("run_streaming.source_hash",return_value="oldhash"):
                self.assertTrue(cleanup_upgrade_compatible(old,current))

if __name__=="__main__":
    unittest.main()
