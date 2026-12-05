"""Bound a collector attempt, terminate its process group, then allow artifact upload."""
import argparse
import os
import signal
import subprocess
import time
from pathlib import Path
from navigation_resume import write
from navigation_progress import heartbeat


def run(command, output, seconds):
    output = Path(output)
    process = subprocess.Popen(command, start_new_session=os.name != "nt")
    deadline=time.monotonic()+seconds
    last_publish=0
    try:
        while True:
            current=time.monotonic()
            heartbeat(output,publish=current-last_publish>=300)
            if current-last_publish>=300:last_publish=current
            remaining=deadline-time.monotonic()
            if remaining<=0:raise subprocess.TimeoutExpired(command,seconds)
            try:
                rc=process.wait(timeout=min(60,remaining))
                break
            except subprocess.TimeoutExpired:
                if time.monotonic()>=deadline:raise
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait()
        write(output / "shard_timeout.json", {"status": "incomplete_time_budget", "seconds": seconds})
        if (output / "backlog_status.json").exists():
            from navigation_resume import read
            state=read(output / "backlog_status.json")
            write(output / "backlog_status.json", {**state,"status":"PARTIAL","reason":"time_budget"})
        print("Time budget exhausted; checkpoint retained", flush=True)
        heartbeat(output,publish=True)
        return
    if rc:
        write(output / "shard_failed.json", {"status": "collector_failed", "exit_code": rc})
        heartbeat(output,publish=True)
        raise SystemExit(rc)
    (output / "shard_failed.json").unlink(missing_ok=True)
    heartbeat(output,publish=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", required=True)
    p.add_argument("--seconds", type=int, required=True)
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args()
    run(a.command[1:] if a.command[0] == "--" else a.command, a.output, a.seconds)
