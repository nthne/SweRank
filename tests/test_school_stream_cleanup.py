"""Regression tests for scratch cleanup and preservation of archive protocol."""
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src/collect"))
sys.path.insert(0,str(ROOT/"server_crawl_5000"))
from school_stream_control import remove_scratch
from navigation_resume import read, write
from run_streaming import adopt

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

if __name__=="__main__":
    unittest.main()
