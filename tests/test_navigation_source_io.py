import io
from pathlib import Path
import subprocess
import sys
import os
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/collect'))
import navigation_source_io as source_io


class SourceIOTests(unittest.TestCase):
    def test_lfs_payload_is_not_downloaded_for_source_checkout_or_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'repo';root.mkdir()
            def git(*args,input=None):
                return source_io.git_run(['git','-C',str(root),*args],input=input,capture_output=True,check=True,timeout=20).stdout.strip()
            git('init','-q');git('config','user.name','Source test');git('config','user.email','source@example.invalid')
            git('config','filter.lfs.process','git-lfs filter-process');git('config','filter.lfs.required','true')
            pointer=b'version https://git-lfs.github.com/spec/v1\noid sha256:'+b'1'*64+b'\nsize 536870912\n'
            blob=git('hash-object','-w','--stdin',input=pointer).decode()
            attributes=git('hash-object','-w','--stdin',input=b'*.bin filter=lfs diff=lfs merge=lfs -text\n').decode()
            tree=git('mktree',input=f'100644 blob {attributes}\t.gitattributes\n100644 blob {blob}\tweights.bin\n'.encode()).decode()
            commit=git('commit-tree',tree,'-m','LFS fixture').decode()
            # No remote/object exists; smudging would fail or try to download.
            git('checkout','-q','--force',commit)
            self.assertEqual((root/'weights.bin').read_bytes(),pointer)
            data=git('archive','--format=tar',commit)
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                self.assertEqual(archive.extractfile('weights.bin').read(),pointer)

    @unittest.skipUnless(os.name=='nt','Windows process tree cleanup')
    def test_timeout_stops_child_processes_holding_clone_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            pid_file=Path(temporary)/'child.pid'
            script=('import subprocess,sys,time,pathlib; '
                    'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]); '
                    f'pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); time.sleep(30)')
            with self.assertRaises(subprocess.TimeoutExpired):source_io.git_run([sys.executable,'-c',script],timeout=2,capture_output=True)
            child=int(pid_file.read_text())
            import ctypes
            from ctypes import wintypes
            kernel=ctypes.WinDLL('kernel32',use_last_error=True)
            kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];kernel.OpenProcess.restype=wintypes.HANDLE
            handle=kernel.OpenProcess(0x00100000,False,child)
            if handle:
                kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
                kernel.CloseHandle.argtypes=[wintypes.HANDLE]
                try:self.assertEqual(kernel.WaitForSingleObject(handle,3000),0)
                finally:kernel.CloseHandle(handle)

    def test_windows_checkout_preserves_python_and_archive_with_invalid_fixture_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'repo';root.mkdir()
            def git(*args,input=None):
                return subprocess.run(['git','-C',str(root),*args],input=input,capture_output=True,check=True).stdout.strip()
            git('init','-q');git('config','user.name','Source test');git('config','user.email','source@example.invalid')
            python=git('hash-object','-w','--stdin',input=b'def target():\n    return 1\n').decode()
            fixture=git('hash-object','-w','--stdin',input=b'fixture').decode()
            nested=git('mktree',input=f'100644 blob {fixture}\tREADME.txt\n'.encode()).decode()
            for _ in range(18):nested=git('mktree',input=f'040000 tree {nested}\tlong_fixture_directory\n'.encode()).decode()
            tree=git('mktree',input=(f'100644 blob {python}\tmodule.py\n100644 blob {fixture}\tbad:name.txt\n040000 tree {nested}\tfixtures\n').encode()).decode()
            commit=git('commit-tree',tree,'-m','fixture').decode()
            with patch.object(source_io,'WINDOWS',True):
                omitted=source_io.prepare_windows_checkout(root,commit)
            self.assertIn('bad:name.txt',omitted)
            self.assertTrue(any(name.endswith('README.txt') for name in omitted))
            git('checkout','-q','--force',commit)
            self.assertEqual((root/'module.py').read_text(),'def target():\n    return 1\n')
            archive=root.parent/'snapshot.tar.gz'
            archive.write_bytes(git('archive','--format=tar.gz',commit))
            with tarfile.open(archive) as snapshot:
                self.assertEqual(snapshot.extractfile('bad:name.txt').read(),b'fixture')
            extracted=root.parent/'extracted';extracted.mkdir()
            with patch.object(source_io,'WINDOWS',True):source_io.extract_snapshot(archive,extracted)
            self.assertEqual((extracted/'module.py').read_bytes(),(root/'module.py').read_bytes())

    def test_unrepresentable_python_is_not_silently_dropped(self):
        for name in ['src/bad:name.py','git~1/hooks/payload.py','.git/hooks/payload.py']:
            with self.assertRaisesRegex(ValueError,'Python source'):
                source_io.windows_omissions([name],'C:/workspace')

    def test_sparse_rules_cannot_be_injected_or_drop_case_colliding_python(self):
        with self.assertRaises(ValueError):source_io.windows_omissions(['bad\n/*'],'C:/workspace')
        with self.assertRaises(ValueError):source_io.windows_omissions(['a.py','A.py'],'C:/workspace')

    def test_snapshot_cannot_escape_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);archive=root/'unsafe.tar.gz'
            with tarfile.open(archive,'w:gz') as snapshot:
                item=tarfile.TarInfo('../escape.py');item.size=4;snapshot.addfile(item,io.BytesIO(b'pass'))
            with self.assertRaises(tarfile.FilterError):source_io.extract_snapshot(archive,root/'extract')


if __name__=='__main__':unittest.main()
