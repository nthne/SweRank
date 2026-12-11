"""Durable remote expansion controller: finish batches, then discover until 1000 selected."""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time
import zipfile

from expansion_policy import EXHAUST, available_repositories
from navigation_exclusions import Exclusions
from navigation_resume import read, write
from prepare_screened_expansion import check_batch, goal_complete, processed_ids, validate_report
from prepare_screened_pilot import validate_screening_checkpoint
from screening_common import sha
from screening_yield_audit import audit_screening

REPO = "nthne/SweRank"
WORKFLOW = "navigation-full-expansion.yml"


class GitHub:
    def __init__(self, head):
        self.head = head

    def command(self, *args, binary=False):
        value = subprocess.run(["gh", *map(str, args)], capture_output=True, check=False)
        if value.returncode:
            raise RuntimeError(value.stderr.decode("utf8", errors="replace"))
        return value.stdout if binary else value.stdout.decode("utf8")

    def api(self, path):
        return json.loads(self.command("api", f"repos/{REPO}/"+path))

    def dispatch(self, workflow, **inputs):
        if self.api("git/ref/heads/main")["object"]["sha"] != self.head:
            raise ValueError("main moved; review the new implementation before continuing")
        args = ["workflow", "run", workflow, "--repo", REPO, "--ref", "main"]
        for key, value in inputs.items():
            args += ["-f", f"{key}={value}"]
        output = self.command(*args)
        match = re.search(r"github.com/nthne/SweRank/actions/runs/(\d+)", output)
        if not match:
            raise RuntimeError("Dispatch submitted without an identifiable run; inspect before retrying")
        return int(match[1])

    def run(self, run):
        # A newly dispatched run can briefly be absent from run-view; retry reads only.
        for attempt in range(7):
            try:
                return self.api(f"actions/runs/{run}")
            except RuntimeError as exc:
                if "404" not in str(exc) or attempt == 6:
                    raise
                time.sleep(10)

    def artifacts(self, run):
        artifacts, page = [], 1
        while True:
            result = self.api(f"actions/runs/{run}/artifacts?per_page=100&page={page}")
            artifacts.extend(result["artifacts"])
            if len(artifacts) >= result["total_count"]:
                break
            if not result["artifacts"]:
                raise ValueError("incomplete artifact pagination")
            page += 1
        if len({a["id"] for a in artifacts}) != len(artifacts) or len(artifacts) != result["total_count"]:
            raise ValueError("artifact inventory changed during pagination")
        return artifacts

    def download(self, run, name, root):
        directory = Path(root)/f"{run}-{name}"
        if directory.exists():
            return directory
        matches = [a for a in self.artifacts(run) if a["name"] == name and not a["expired"]]
        if len(matches) != 1 or not matches[0].get("digest", "").startswith("sha256:"):
            raise ValueError("missing immutable artifact: "+name)
        artifact = matches[0]
        data = self.command("api", f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip", binary=True)
        if hashlib.sha256(data).hexdigest() != artifact["digest"].split(":", 1)[1]:
            raise ValueError("downloaded artifact digest mismatch")
        temporary = directory.with_name(directory.name+".tmp")
        temporary.mkdir(parents=True)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for entry in archive.infolist():
                if temporary.resolve() not in (temporary/entry.filename).resolve().parents:
                    raise ValueError("unsafe artifact archive path")
            archive.extractall(temporary)
        temporary.replace(directory)
        return directory


def initial_state(screening=47875997550, baseline=48018547869, gate=48018547869):
    return {"schema": "full-expansion-controller-v1", "execution_policy": EXHAUST,
            "phase": "PLAN", "screening_run": int(screening), "baseline_run": int(baseline),
            "gate_run": int(gate), "batch_number": 1, "wave": 1, "active_run": 0, "resumes": 0}


def advance(state, github, root):
    """One idempotent observation or one dispatch. Persist returned state before another step."""
    state = dict(state)
    if state.get("schema") != "full-expansion-controller-v1" or state.get("execution_policy") != EXHAUST:
        raise ValueError("invalid explicitly authorized controller state")
    phase = state["phase"]
    if phase == "PLAN":
        baseline = github.download(state["baseline_run"], "master-quality-report", root)
        summary, rows = validate_report(baseline)
        if goal_complete(summary):
            return {**state, "phase": "COMPLETE", "selected": summary["selected_unique_issues"], "active_run": 0}
        ranking = github.download(state["screening_run"], "screening-report", root)
        for name, digest in read(ranking/"checksums.json").items():
            if Path(name).name != name or sha(ranking/name) != digest:
                raise ValueError("ranking checksum mismatch")
        ranked = [json.loads(line) for line in (ranking/"repository_ranking.jsonl").read_text().splitlines() if line]
        validate_screening_checkpoint(read(ranking/"screening_summary.json"), ranked)
        frozen = github.download(state["baseline_run"], "master-input", root)
        old_names = {r["row"]["repo"].lower() for r in rows.values()}
        with (baseline/"inventory.csv").open(encoding="utf8", newline="") as stream:
            old_names.update(r["repo"].lower() for r in csv.DictReader(stream) if r["collection_status"] != "unstarted")
        available = available_repositories(ranked, processed_ids(baseline, rows.values()), old_names,
                                           Exclusions([read(frozen/"exclusions.json")]), EXHAUST)
        state.update(selected=summary["selected_unique_issues"], remaining_repositories=len(available))
        write(Path(root)/"screening-yield-audit.json", audit_screening(ranked, baseline, rows, available))
        if not available:
            if state.get("stop_after_current_pool"):
                return {**state, "phase": "POOL_EXHAUSTED", "active_run": 0}
            wave = state["wave"]+1
            active = github.dispatch("navigation-discover.yml", backlog_run=state["baseline_run"],
                                     batch_id=f"expansion-auto-{wave:03d}", count=1000,
                                     screening_session=f"screening-auto-{wave:03d}")
            return {**state, "phase": "DISCOVERY", "wave": wave, "active_run": active,"active_head":github.head}
        active = github.dispatch("navigation-expansion-prepare.yml", source_run=state["screening_run"],
                                 baseline_run=state["baseline_run"], gate_run=state["gate_run"],
                                 batch_number=state["batch_number"], count=min(100, len(available)),
                                 execution_policy=EXHAUST)
        return {**state, "phase": "PREPARATION", "active_run": active, "resumes": 0,"active_head":github.head}
    if phase in ("COMPLETE", "POOL_EXHAUSTED"):
        return state
    run = github.run(state["active_run"])
    active_head=state.get("active_head",github.head)
    if "active_head" in state and not re.fullmatch(r"[a-f0-9]{40}",active_head):
        raise ValueError("invalid explicitly reviewed active run head")
    expected = {"PREPARATION": "navigation-expansion-prepare.yml", "EVALUATION": "master-navigation-v2.yml",
                "DISCOVERY": "navigation-discover.yml", "SCREENING": "navigation-screening.yml"}.get(phase)
    if not expected or run["path"] != ".github/workflows/"+expected or run["head_sha"] != active_head:
        raise ValueError("active run workflow or reviewed head mismatch")
    if run["status"] != "completed":
        return state
    if run["conclusion"] != "success":
        # One-shot reviewed recovery, not an automatic retry of arbitrary failures.
        approval = state.get("reviewed_failure_resume")
        if (phase != "EVALUATION" or run["conclusion"] != "failure"
                or approval != {"run_id": 48708089757, "head_sha": "b7acc0bd55d7de73dbee0d066bd7029d64a025c8",
                                "preparation_run": 48707741422, "baseline_run": 48696194565}
                or state["active_run"] != approval["run_id"] or active_head != approval["head_sha"]
                or state["preparation_run"] != approval["preparation_run"] or state["baseline_run"] != approval["baseline_run"]):
            raise ValueError(f"{phase} run {state['active_run']} failed; retained checkpoints require inspection")
        report = github.download(state["active_run"], "master-quality-report", root)
        summary = read(report/"summary.json")
        if (summary["status"] != "PARTIAL" or summary["missing_shards"] or summary["integrity_errors"]
                or summary["benchmark_overlap"] or summary["selected_unique_issues"] != 414
                or summary["backlog_pending"] != 9):
            raise ValueError("Reviewed failed-run report changed; inspect before resume")
        artifacts = github.artifacts(state["active_run"])
        live = {a["name"] for a in artifacts if not a["expired"] and a.get("digest", "").startswith("sha256:")}
        required = {f"master-shard-{n}" for n in range(20)} | {f"master-index-{n}" for n in range(20)}
        if not required <= live:
            raise ValueError("Reviewed resume lacks all immutable shard/index artifacts")
        active = github.dispatch("master-navigation-v2.yml", mode="expansion", input_run=state["preparation_run"],
                                 primary_run=state["active_run"], index_run=state["active_run"], pilot_manifest="")
        state.pop("reviewed_failure_resume")
        return {**state, "active_run": active, "resumes": state["resumes"]+1, "active_head": github.head}
    if phase == "PREPARATION":
        preparation = state["active_run"]
        frozen = github.download(preparation, "master-input", root)
        manifest = read(frozen/"pilot_manifest.json")
        if (manifest.get("execution_policy") != EXHAUST or manifest["scope"] != "screened_expansion"
                or manifest["baseline_run"] != str(state["baseline_run"])):
            raise ValueError("preparation scope or baseline mismatch")
        active = github.dispatch("master-navigation-v2.yml", mode="expansion", input_run=preparation,
                                 primary_run=0, index_run="", pilot_manifest="")
        return {**state, "phase": "EVALUATION", "preparation_run": preparation, "active_run": active,"active_head":github.head}
    if phase == "EVALUATION":
        report = github.download(state["active_run"], "master-quality-report", root)
        summary = read(report/"summary.json")
        if summary["integrity_errors"] or summary["benchmark_overlap"]:
            raise ValueError("evaluation integrity or benchmark gate failed")
        if summary["status"] != "COMPLETE":
            if state["resumes"] >= 8:
                raise ValueError("batch still incomplete after eight resumes; inspect retained checkpoint")
            active = github.dispatch("master-navigation-v2.yml", mode="expansion", input_run=state["preparation_run"],
                                     primary_run=state["active_run"], index_run=state["active_run"], pilot_manifest="")
            return {**state, "active_run": active, "resumes": state["resumes"]+1,"active_head":github.head}
        frozen = github.download(state["preparation_run"], "master-input", root)
        baseline = github.download(state["baseline_run"], "master-quality-report", root)
        metrics = check_batch(baseline, report, read(frozen/"pilot_manifest.json"))
        # Preserve the measured HOLD when yield is low; this policy continues only after hard checks pass.
        write(Path(root)/f"batch-{state['batch_number']:04d}-validation.json", metrics)
        return {**state, "phase": "COMPLETE" if metrics["goal_reached"] else "PLAN",
                "baseline_run": state["active_run"], "active_run": 0, "batch_number": state["batch_number"]+1,
                "selected": metrics["global_selected"], "last_batch": metrics}
    if phase == "DISCOVERY":
        active = github.dispatch("navigation-screening.yml", mode="prs", source_run=state["active_run"],
                                 baseline_run=state["baseline_run"], session=f"screening-auto-{state['wave']:03d}",
                                 linked_budget=0, pr_pages=1, max_requests=900)
        return {**state, "phase": "SCREENING", "active_run": active,"active_head":github.head}
    inventory = github.artifacts(state["active_run"])
    caches = [a for a in inventory if re.fullmatch(r"screening-cache-\d+", a["name"]) and not a["expired"]]
    if {a["name"] for a in caches} != {f"screening-cache-{n}" for n in range(20)} or len(caches) != 20:
        raise ValueError("new discovery pool lacks all twenty screening caches")
    return {**state, "phase": "PLAN", "screening_run": state["active_run"], "active_run": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=""); parser.add_argument("--minutes", type=int, default=285)
    args = parser.parse_args()
    state = json.loads(args.state) if args.state else initial_state()
    github = GitHub(os.environ["GITHUB_SHA"]); root = Path("controller"); root.mkdir(exist_ok=True)
    deadline = time.monotonic()+args.minutes*60
    try:
        while time.monotonic() < deadline:
            state = advance(state, github, root)
            write(root/"state.json", state)
            print(json.dumps(state), flush=True)
            if state["phase"] in ("COMPLETE", "POOL_EXHAUSTED"):
                return
            time.sleep(55)
        successor = github.dispatch(WORKFLOW, state=json.dumps(state, separators=(",", ":")))
        write(root/"successor.json", {"run_id": successor, "state": state})
        print(json.dumps({"continued_in_run": successor}), flush=True)
    except Exception as exc:
        write(root/"attention.json", {"error": str(exc), "state": state})
        raise


if __name__ == "__main__":
    main()
