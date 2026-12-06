"""Freeze the candidate pool, current benchmark union and latest validated baseline."""
import argparse
from pathlib import Path
import shutil
from navigation_resume import write
from screening_common import inputs, MODEL_REVISION


def prepare(source, baseline, revision, exclusions, output, baseline_run, session):
    source, baseline, output = Path(source), Path(baseline), Path(output)
    if output.exists():
        raise ValueError("screening input already exists")
    if Path(revision).read_text().strip() != MODEL_REVISION:
        raise ValueError("frozen model revision mismatch")
    _, _, _, _, provenance, _ = inputs(source, baseline, baseline_run, exclusions)
    output.mkdir(parents=True)
    shutil.copytree(source, output/"candidates")
    shutil.copytree(baseline, output/"baseline")
    shutil.copy2(exclusions, output/"exclusions.json")
    shutil.copy2(revision, output/"model_revision.txt")
    write(output/"session.json", {"session": session, "baseline_run": str(baseline_run), "provenance": provenance})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("input", "baseline", "revision", "exclusions", "output", "baseline-run", "session"):
        p.add_argument("--"+name, required=True)
    a = p.parse_args()
    prepare(a.input, a.baseline, a.revision, a.exclusions, a.output, a.baseline_run, a.session)
