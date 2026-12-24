"""Wait for the verified raw publication, then publish its frozen final report."""
import argparse
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from navigation_resume import read, write


def running(pid):
    # Signal-based liveness checks are unsafe on Windows.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return False
        raise OSError('Cannot inspect publication process')
    try:
        exit_code = ctypes.c_ulong()
        if not kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(exit_code)):
            raise OSError('Cannot read publication process status')
        return exit_code.value == 259
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def finish(root, uploader_pid):
    status_path = root / 'publication_pipeline_status.json'
    base_path = root / 'publication/local1400-20261222T133000Z/publication.json'
    final_path = root / 'final-report-publication/publication.json'

    def status(stage, state='RUNNING', **extra):
        write(status_path, {'status': state, 'stage': stage,
                           'updated_at_utc': datetime.now(timezone.utc).isoformat(),
                           'supervisor_pid': os.getpid(), 'uploader_pid': uploader_pid,
                           **extra})

    try:
        while not base_path.exists():
            status('upload_raw_dataset')
            if not running(uploader_pid):
                raise RuntimeError('Raw uploader exited without a verified READY publication; inspect publication-upload.err.log')
            time.sleep(10)
        if read(base_path)['status'] != 'READY':
            raise ValueError('Raw publication is not verified')
        if not final_path.exists():
            status('publish_final_summary')
            subprocess.run([sys.executable, '-u', str(Path(__file__).with_name('publish_sync_report.py')),
                            '--root', str(root)], check=True)
        record = read(final_path)
        if record['status'] != 'READY':
            raise ValueError('Final summary is not verified')
        status('finished', 'COMPLETE', release_url=record['release_url'],
               production_issues=record['totals']['qualified_unique_production'],
               including_teacher=record['totals']['qualified_unique_including_teacher'])
    except Exception as error:
        status('failed', 'ERROR', error=type(error).__name__ + ': ' + str(error))
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--uploader-pid', type=int, required=True)
    args = parser.parse_args()
    finish(args.root.resolve(), args.uploader_pid)
