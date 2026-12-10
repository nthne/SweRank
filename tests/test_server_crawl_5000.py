"""Offline integration checks for the Windows school-server handoff and Git publication."""
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "server_crawl_5000"
sys.path.insert(0, str(FOLDER))
import sync_results as sync


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, FOLDER / filename)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


runner = module("school_server_runner", "run.py")
discovery = module("school_server_discovery", "discover.py")


def command(folder, *args):
    result = subprocess.run(["git", *args], cwd=folder, text=True, capture_output=True, check=True)
    return result.stdout.strip()


class SchoolFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)

    def runtime(self):
        runtime = self.base / "runtime"
        sync.save(runtime / "state.json", {"run_id": "test-run"})
        sync.save(runtime / "run_status.json", {"status": "COMPLETE"})
        sync.save(runtime / "report/summary.json", {"status": "COMPLETE"})
        sync.save(runtime / "raw/repos/one/issue.json", {"query": "full query", "target": "a.py/f"})
        (runtime / "raw/repos/one/snapshot.tar.gz").write_bytes(os.urandom(7000))
        sync.save(runtime / "raw/repos/one/embedding_cache/secret-cache.json", {"vectors": [1, 2]})
        return runtime


class SchoolServerTests(SchoolFixture):
    def test_real_frozen_batch_has_5000_unique_disjoint_public_repositories(self):
        config, names, rows = runner.validate_batch()
        self.assertEqual(config["candidate_count"], 5000)
        self.assertEqual(len(names), 5000)
        self.assertEqual(len({row["repo_id"] for row in rows}), 5000)

    def test_frozen_hashes_survive_windows_checkout_and_reject_content_change(self):
        folder = self.base / "batch"
        folder.mkdir()
        for name in ("config.json", "validation.json", "repositories.txt", "candidate_metadata.json",
                     "exclusions.json", "prior_repositories.json", "repository_urls.txt", "discovery_audit.json"):
            value = (FOLDER / name).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            (folder / name).write_bytes(value)
        runner.validate_batch(folder)
        with (folder / "repositories.txt").open("ab") as stream:
            stream.write(b"extra/repo\r\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            runner.validate_batch(folder)

    def test_existing_snapshot_unions_candidates_ids_aliases_and_ignored_inventory(self):
        command(self.base, "init", "-b", "main")
        (self.base / ".gitignore").write_text("outputs/\n", encoding="utf8")
        sync.save(self.base / "manifests/batch/candidate_metadata.json", [
            {"repo_id": 10, "repo": "Owner/Old", "aliases": ["Owner/Renamed"]}])
        sync.save(self.base / "manifests/batch/prior_repositories.json", {"repo_ids": ["11"], "repo_names": ["Prior/Repo"]})
        output = self.base / "outputs/cache"
        output.mkdir(parents=True)
        (output / "inventory.csv").write_text("repo_id,repo\n12,cache/repo\n", encoding="utf8")
        destination = self.base / "manifests/prior.json"
        snapshot = discovery.snapshot_existing(self.base, destination)
        self.assertTrue({"owner/old", "owner/renamed", "prior/repo", "cache/repo"} <= set(snapshot["repo_names"]))
        self.assertTrue({"10", "11", "12"} <= set(snapshot["repo_ids"]))

    def test_archive_split_roundtrip_retains_raw_and_omits_only_rebuildable_caches(self):
        runtime = self.runtime()
        export = self.base / "export"
        manifest = sync.package(runtime, export, part_bytes=1024)
        self.assertGreater(len(manifest["parts"]), 1)
        self.assertTrue(all(row["bytes"] <= 1024 for row in manifest["parts"]))
        restored = self.base / "restored"
        sync.restore(export, restored)
        self.assertEqual((runtime / "raw/repos/one/snapshot.tar.gz").read_bytes(),
                         (restored / "raw/repos/one/snapshot.tar.gz").read_bytes())
        self.assertFalse((restored / "raw/repos/one/embedding_cache").exists())
        self.assertEqual(json.loads((restored / "raw/repos/one/issue.json").read_text())["query"], "full query")
        part = export / manifest["parts"][0]["name"]
        part.write_bytes(part.read_bytes() + b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            sync.restore(export, self.base / "bad-restored")
        self.assertFalse((self.base / "bad-restored").exists())

    def test_existing_snapshot_without_ripgrep_preserves_ignored_sources_and_skips_validation_copies(self):
        sync.save(self.base / "manifests/batch/candidate_metadata.json", [
            {"repo_id": 11, "repo": "owner/assigned", "aliases": ["owner/alias"]}])
        path = self.base / "outputs/cache/inventory.csv"
        path.parent.mkdir(parents=True)
        path.write_text("repo_id,repo\n12,owner/cached\n", encoding="utf8")
        excluded = self.base / "outputs/navigation-final-validation-v2/selected/repository.json"
        excluded.parent.mkdir(parents=True)
        excluded.write_text("not JSON: this validation copy must not be scanned", encoding="utf8")
        with patch.object(discovery.shutil, "which", return_value=None):
            snapshot = discovery.snapshot_existing(self.base, self.base / "snapshot.json")
        self.assertEqual(set(snapshot["repo_names"]), {"owner/assigned", "owner/alias", "owner/cached"})
        self.assertEqual(set(snapshot["repo_ids"]), {"11", "12"})

    def test_restore_rejects_path_traversal_and_links(self):
        for number, name in enumerate(("../escape.txt", "C:/escape.txt", "bad\\path.txt", "symlink")):
            with self.subTest(name=name):
                source = self.base / f"malicious-{number}"
                source.mkdir()
                buffer = io.BytesIO()
                with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                    entry = tarfile.TarInfo(name)
                    if name == "symlink":
                        entry.type = tarfile.SYMTYPE
                        entry.linkname = "../escape.txt"
                        archive.addfile(entry)
                    else:
                        entry.size = 1
                        archive.addfile(entry, io.BytesIO(b"x"))
                part = source / "dataset.tar.gz.part00001"
                part.write_bytes(buffer.getvalue())
                sync.save(source / "archive.json", {"parts": [{"name": part.name, "bytes": part.stat().st_size,
                    "sha256": sync.digest(part)}]})
                with self.assertRaisesRegex(ValueError, "Unsafe archive"):
                    sync.restore(source, self.base / f"restore-{number}")
        self.assertFalse((self.base / "escape.txt").exists())

    def test_markers_without_all_frozen_repository_identities_are_incomplete(self):
        raw = self.base / "raw"
        rows = [{"repo": "z/repo", "repo_id": 2}, {"repo": "a/repo", "repo_id": 1}]
        sync.save(raw / "master-shard-0/shard_complete.json", {})
        sync.save(raw / "master-shard-1/shard_complete.json", {})
        first = runner.coverage(raw, [row["repo"] for row in rows], rows, 2)
        self.assertEqual(first["completed_repositories"], 0)
        sync.save(raw / "master-shard-0/repos/a__repo/complete.json", {})
        sync.save(raw / "master-shard-0/repos/a__repo/repository.json", {"id": 999})
        second = runner.coverage(raw, [row["repo"] for row in rows], rows, 2)
        self.assertEqual(second["identity_mismatches"], ["a/repo"])

    def test_os_lock_recovers_after_prior_run_without_removing_checkpoints(self):
        path = self.base / "lock"
        with runner.exclusive_run(path):
            with self.assertRaisesRegex(RuntimeError, "already"):
                with runner.exclusive_run(path):
                    self.fail("Duplicate runner acquired the lock")
        with runner.exclusive_run(path):
            self.assertTrue(path.exists())

    def test_bounded_attempt_kills_its_process_and_keeps_terminal_log(self):
        runtime = self.base / "bounded"
        started = time.monotonic()
        code = runner.execute([sys.executable, "-u", "-c", "import time; print('checkpoint', flush=True); time.sleep(30)"], runtime, 0.5)
        self.assertEqual(code, 124)
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("checkpoint", (runtime / "pipeline.log").read_text(encoding="utf8"))
        self.assertEqual(list((runtime / "tmp").iterdir()), [])

    def test_retry_progress_ignores_rewritten_graph_but_counts_committed_embedding_work(self):
        raw = self.base / "progress"
        graph = raw / "repos/one/issues/1/graph.json"
        sync.save(graph, {"nodes": ["a", "b"], "edges": []})
        cache = raw / "repos/one/embedding_cache/vectors.sqlite3"
        cache.parent.mkdir(parents=True)
        with closing(sqlite3.connect(cache)) as database, database:
            database.execute("CREATE TABLE vectors (key TEXT PRIMARY KEY)")
        before = runner.progress_signature(raw)
        sync.save(graph, {"nodes": ["a", "b"], "edges": []})
        self.assertEqual(before, runner.progress_signature(raw))
        with closing(sqlite3.connect(cache)) as database, database:
            database.execute("INSERT INTO vectors VALUES ('finished-vector')")
        self.assertNotEqual(before, runner.progress_signature(raw))

    def test_full_postprocessing_uses_existing_valid_raw_fixture_without_network_or_model(self):
        from navigation_fixtures import shard, issue
        runtime = self.base / "full-flow"
        raw = shard(runtime / "raw/master-shard-0", 0, 1)
        row, _ = issue(raw)
        repo = raw / "repos/owner__repo"
        report = {"repo": "owner/repo", "status": "complete", "prs_inspected": 2}
        sync.save(repo / "collection.json", {"rows": [row], "report": report})
        sync.save(repo / "complete.json", {**report, "issue_errors": 0})
        sync.save(raw / "shard_complete.json", {})
        outcome = runner.finalize(runtime, {"shard_count": 1, "model_revision": "revision"},
                                  ["owner/repo"], [{"repo": "owner/repo", "repo_id": 1}])
        self.assertEqual(outcome["status"], "COMPLETE")
        self.assertEqual(outcome["summary"]["selected_unique_issues"], 1)
        self.assertTrue((runtime / "selected/selected_issues.csv").is_file())
        self.assertTrue((runtime / "inventory/inventory.csv").is_file())


class GitPublicationTests(SchoolFixture):
    def prepare_git(self):
        root = self.base / "code"
        root.mkdir()
        command(root, "init", "-b", "main")
        command(root, "config", "user.name", "School crawl test")
        command(root, "config", "user.email", "test@example.invalid")
        command(root, "config", "commit.gpgsign", "false")
        (root / "README.md").write_text("original code\n", encoding="utf8")
        (root / ".gitattributes").write_text("server_crawl_5000/runs/** -text\n", encoding="utf8")
        (root / ".gitignore").write_text("*.csv\n*.gz\n", encoding="utf8")
        command(root, "add", ".")
        command(root, "commit", "-m", "Initial code")
        bare = self.base / "origin.git"
        command(self.base, "init", "--bare", "--initial-branch=main", str(bare))
        command(root, "remote", "add", "origin", str(bare))
        command(root, "push", "-u", "origin", "main")
        (root / "README.md").write_text("user uncommitted edit\n", encoding="utf8")
        runtime = self.runtime()
        export = self.base / "export"
        sync.package(runtime, export, part_bytes=8192)
        config = {"remote": "origin", "branch": "main", "repository": "nthne/SweRank"}
        return root, bare, runtime, export, config

    def test_publish_rebases_over_concurrent_main_preserves_user_edits_and_is_idempotent(self):
        root, bare, runtime, export, config = self.prepare_git()
        real_git = sync.git
        injected = False

        def racing_git(directory, *args, **kwargs):
            nonlocal injected
            if args[0] == "push" and not injected:
                title = real_git(directory, "log", "-1", "--format=%s", capture=True)
                if title.startswith("Store school"):
                    injected = True
                    peer = self.base / "peer"
                    command(self.base, "clone", str(bare), str(peer))
                    command(peer, "config", "user.name", "Concurrent author")
                    command(peer, "config", "user.email", "peer@example.invalid")
                    command(peer, "config", "commit.gpgsign", "false")
                    (peer / "peer.txt").write_text("concurrent main commit\n", encoding="utf8")
                    command(peer, "add", "peer.txt")
                    command(peer, "commit", "-m", "Concurrent main change")
                    command(peer, "push", "origin", "main")
            return real_git(directory, *args, **kwargs)

        with patch.object(sync, "remote_matches", return_value=True), patch.object(sync, "git", side_effect=racing_git):
            published = sync.publish(root, runtime, export, "test-run", config, pause=lambda _: None)
        self.assertTrue(injected)
        self.assertEqual(command(bare, "rev-parse", "main"), published)
        self.assertEqual(command(bare, "show", "main:peer.txt"), "concurrent main commit")
        self.assertEqual(command(root, "status", "--short"), "M README.md")
        with patch.object(sync, "remote_matches", return_value=True):
            second = sync.publish(root, runtime, export, "test-run", config, pause=lambda _: None)
        self.assertEqual(second, published)
        ready = json.loads(command(bare, "show", "main:server_crawl_5000/runs/test-run/publication.json"))
        self.assertEqual(ready["status"], "READY")

    def test_retry_recovers_committed_unsent_and_staged_files_after_network_failure(self):
        root, bare, runtime, export, config = self.prepare_git()
        real_git = sync.git

        def failing_git(directory, *args, **kwargs):
            if args[0] == "push" and real_git(directory, "log", "-1", "--format=%s", capture=True).startswith("Store school"):
                raise RuntimeError("simulated offline connection")
            return real_git(directory, *args, **kwargs)

        with patch.object(sync, "remote_matches", return_value=True), patch.object(sync, "git", side_effect=failing_git):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                sync.publish(root, runtime, export, "test-run", config, pause=lambda _: None)
        self.assertTrue((export / "archive.json").exists())
        worktree = runtime / "publisher"
        target = worktree / "server_crawl_5000/runs/test-run/summary.json"
        shutil.copy2(export / "summary.json", target)
        command(worktree, "add", "--force", "--", target.relative_to(worktree).as_posix())
        with patch.object(sync, "remote_matches", return_value=True):
            published = sync.publish(root, runtime, export, "test-run", config, pause=lambda _: None)
        self.assertEqual(command(bare, "rev-parse", "main"), published)
        self.assertEqual(command(root, "status", "--short"), "M README.md")


if __name__ == "__main__":
    unittest.main()
