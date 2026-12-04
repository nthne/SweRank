"""Bound a collector attempt, terminate its process group, then allow artifact upload."""
import argparse
import os
import signal
import subprocess
from pathlib import Path
from navigation_resume import write


def run(command, output, seconds):
    output = Path(output)
    process = subprocess.Popen(command, start_new_session=os.name != "nt")
    try:
        rc = process.wait(timeout=seconds)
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
        print("Time budget exhausted; checkpoint retained", flush=True)
        return
    if rc:
        write(output / "shard_failed.json", {"status": "collector_failed", "exit_code": rc})
        raise SystemExit(rc)
    (output / "shard_failed.json").unlink(missing_ok=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", required=True)
    p.add_argument("--seconds", type=int, required=True)
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args()
    run(a.command[1:] if a.command[0] == "--" else a.command, a.output, a.seconds)
