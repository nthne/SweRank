"""Reconcile restored raw artifacts by repository ID / issue number without mutating raw."""
import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from navigation_exclusions import Exclusions
from navigation_resume import CONFIG_KEYS, read, write, validate_result, candidates
from navigation_quarantine import validate_quarantine
from navigation_source_io import validated_ineligible


def identity(row):
    return str(row["repo_id"]), int(row["issue_number"])


def canonical_key(record):
    row = record["row"]
    return (row.get("pr_merged_at") or "~", int(row["pr_number"]), row["instance_id"], str(record["issue_dir"]))


def shard_roots(raw):
    raw = Path(raw).resolve()
    return sorted(p.parent for p in raw.rglob("config.json")
                  if read(p).get("schema") == "master-v2")


def load_protocol(raw):
    roots = shard_roots(raw)
    if not roots:
        raise ValueError("no master-v2 shard configuration found")
    configs = [read(s / "config.json") for s in roots]
    # Collection caps may differ across explicitly named batches; retrieval must match.
    keys = ("schema", "model", "model_revision", "embedding_max_tokens", "raw_depth",
            "max_functions", "path_safety_limit", "protocol", "graph_sha256")
    if len({tuple(c.get(k) for k in keys) for c in configs}) != 1:
        raise ValueError("incompatible ranking/graph protocols")
    if any(not (s / "exclusions.json").exists() for s in roots):
        raise ValueError("missing shard exclusions")
    manifests = [read(s / "exclusions.json") for s in roots]
    return roots, configs, Exclusions(manifests)


def reconcile_repository(repo_dir, result_validator=None, read_audit=True):
    """Keep the validated frozen issue row when the same instance has stale metadata."""
    rd = Path(repo_dir)
    result_validator = result_validator or validate_result
    meta = read(rd / "repository.json")
    rows, audits, states, errors = [], [], {}, []
    for name in ("collection.json", "collection_progress.json"):
        if (rd / name).exists():
            states[name] = read(rd / name)
            rows.extend((r, name) for r in states[name].get("rows", []))
    if (rd / "complete.json").exists():
        states["complete.json"] = {"evaluation_marker": read(rd / "complete.json")}
    if read_audit and (rd / "pr_audit.jsonl").exists():
        with (rd / "pr_audit.jsonl").open(encoding="utf8") as stream:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    audit = json.loads(line)
                    # Full PR diffs stay immutable on disk; reconciliation needs only these fields.
                    audits.append({k:audit[k] for k in ("pr_number","status","reason","rows") if k in audit})
                    rows.extend((r, "pr_audit.jsonl") for r in audit.get("rows", []))
                except ValueError as exc:
                    errors.append({"path": str(rd / "pr_audit.jsonl"), "line": number, "error": str(exc)})
    for p in sorted(rd.glob("issues/*/issue.json")):
        rows.append((read(p), str(p.relative_to(rd))))
    instances = {}
    for row, source in rows:
        try:
            if str(row["repo_id"]) != str(meta["id"]) or int(row["issue_number"]) <= 0:
                raise ValueError("collection repository/issue identity conflict")
            if not row["base_commit"] or not row["target"] or not row["repo"]:
                raise ValueError("missing frozen evaluation input")
            instance = row["instance_id"]
            if Path(instance).name != instance or instance in (".", ".."):
                raise ValueError("invalid instance ID")
            d = rd / "issues" / instance
            if instance not in instances:
                instances[instance] = {"row": row, "issue_dir": d, "repo_dir": rd, "sources": []}
            rec = instances[instance]
            if rec["row"] != row:
                frozen = read(d / "issue.json") if (d / "issue.json").exists() else None
                if frozen and result_validator(d)[0]:
                    rec["row"] = frozen
                    rec["frozen_row_policy"] = "validated_issue_json_over_collection"
                else:
                    raise ValueError("conflicting rows for the same instance")
            rec["sources"].append(source)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append({"path": str(rd), "source": source, "error": str(exc)})
    return meta, list(instances.values()), states, audits, errors


def scan(raw, repos_file=None):
    raw = Path(raw).resolve()
    roots, configs, excluded = load_protocol(raw)
    groups, repos, errors, excluded_rows = defaultdict(list), {}, [], []
    frozen_names = candidates(repos_file) if repos_file else []
    for shard, config in zip(roots, configs):
        for rd in sorted((shard / "repos").glob("*")):
            if not rd.is_dir():
                continue
            if not (rd / "repository.json").exists():
                errors.append({"path": str(rd), "error": "missing repository.json; identity cannot be inferred from folder"})
                continue
            meta, records, states, audits, problems = reconcile_repository(rd)
            errors.extend(problems)
            rid, name = str(meta["id"]), meta["full_name"].lower()
            if excluded.matches(rid, name, *(r["row"]["repo"] for r in records)):
                excluded_rows.append({"repo_id": rid, "repo": name, "raw_instances": len(records)})
                continue
            repo = repos.setdefault(rid, {"repo_id": rid, "repo": name, "url": meta.get("html_url", "https://github.com/" + name),
                                          "paths": [], "states": [], "audits": set(), "inspected": 0,"aliases":set()})
            repo["aliases"].update(n for n in frozen_names if n.replace("/","__")==rd.name)
            repo["paths"].append(str(rd.relative_to(raw)))
            repo["states"].extend(states.values())
            repo["audits"].update(a["pr_number"] for a in audits)
            repo["inspected"] = max([repo["inspected"]] + [s.get("prs_inspected", s.get("report", {}).get("prs_inspected", 0)) for s in states.values()])
            for rec in records:
                rec.update(shard=shard, config=config)
                groups[identity(rec["row"])].append(rec)
    canonical, validation_cache, archive_cache = [], {}, {}
    def validate(rec):
        path = rec["issue_dir"]
        if path not in validation_cache:
            validation_cache[path] = validate_result(path, rec["config"]["embedding_max_tokens"], snapshot_cache=archive_cache)
        return validation_cache[path]
    for ident, records in sorted(groups.items()):
        instances = defaultdict(list)
        for record in records:instances[record["row"]["instance_id"]].append(record["row"])
        if any(len({json.dumps(row,sort_keys=True) for row in rows})>1 for rows in instances.values()):
            errors.append({"identity":list(ident),"error":"conflicting frozen rows across restored shards"})
        rec = min(records, key=canonical_key)
        # Prefer an intact copy of this canonical instance, never a later PR variant.
        copies = [r for r in records if r["row"] == rec["row"]]
        rec = next((r for r in sorted(copies, key=canonical_key)
                    if validate(r)[0] or validate_quarantine(r["issue_dir"],r["config"]["max_functions"],archive_cache)[0]), rec)
        valid, reason = validate(rec)
        quarantined, receipt = validate_quarantine(rec["issue_dir"],rec["config"]["max_functions"],archive_cache)
        if (rec["issue_dir"]/"quarantine.json").exists() and not quarantined:
            errors.append({"identity":list(ident),"error":"invalid quarantine: "+receipt})
        if quarantined and read(rec["issue_dir"]/"issue.json") != rec["row"]:
            errors.append({"identity":list(ident),"error":"quarantine frozen row mismatch"})
            quarantined=False
        if quarantined:
            rec["quarantine"] = receipt
            reason = "quarantined_corpus_too_large"
        ineligible=None if valid or quarantined else validated_ineligible(rec['issue_dir'])
        if ineligible and read(rec['issue_dir']/'issue.json')==rec['row']:
            rec['ineligible']=ineligible;reason='ineligible_source_environment'
        if valid and read(rec["issue_dir"] / "issue.json") != rec["row"]:
            valid, reason = False, "frozen row mismatch"
        rec.update(valid=valid, reason=reason, identity=ident,
                   provenance=[{"instance_id": r["row"]["instance_id"], "path": str(r["issue_dir"].relative_to(raw)),
                                "pr_number": r["row"]["pr_number"], "sources": r["sources"]} for r in records])
        canonical.append(rec)
    if repos_file:
        known = {name for r in repos.values() for name in [r["repo"],*r["aliases"]]}
        for name in candidates(repos_file):
            if name not in known and name not in excluded:
                repos["unresolved:" + name] = {"repo_id": "", "repo": name, "url": "https://github.com/" + name,
                                               "paths": [], "states": [], "audits": set(), "inspected": 0}
    failures = []
    for root in roots:
        for pattern in ("shard_failed.json", "repos/*/repo_error.json", "repos/*/api_deferred.json", "repos/*/issues/*/error.json"):
            for p in root.glob(pattern):
                if p.name=="error.json" and (validate_result(p.parent,snapshot_cache=archive_cache)[0] or validate_quarantine(p.parent,snapshot_cache=archive_cache)[0] or validated_ineligible(p.parent)):continue
                failures.append({"path": str(p.relative_to(raw)), **read(p)})
    return {"raw": raw, "roots": roots, "configs": configs, "records": canonical,
            "repos": repos, "errors": errors, "failures": failures, "excluded": excluded_rows}


def pending_record(rec, raw):
    return {"identity": list(rec["identity"]), "row": rec["row"], **{k: rec["row"].get(k) for k in
            ("instance_id", "repo_id", "repo", "issue_number", "base_commit", "pr_number", "target")},
            "shard": str(rec["shard"].relative_to(raw)), "reason": rec["reason"],
            "artifact_path": str(rec["issue_dir"].relative_to(raw)), "provenance": rec["provenance"],
            "failure":read(rec["issue_dir"]/"error.json") if (rec["issue_dir"]/"error.json").exists() else None}


def build_inventory(raw, output, repos_file=None, selected=None):
    data = scan(raw, repos_file)
    output = Path(output)
    if output.resolve() == data["raw"] or data["raw"] in output.resolve().parents:
        raise ValueError("inventory output must be outside raw")
    output.mkdir(parents=True, exist_ok=True)
    records = data["records"]
    selected_ids = set()
    if selected:
        with (Path(selected) / "selected_issues.csv").open(encoding="utf8", newline="") as f:
            selected_ids = {identity(r) for r in csv.DictReader(f)}
        valid_ids = {r["identity"] for r in records if r["valid"]}
        if not selected_ids <= valid_ids:
            raise ValueError("selected index contains non-evaluated identities")
    pending = [pending_record(r, data["raw"]) for r in records if not r["valid"] and not r.get("quarantine") and not r.get('ineligible')]
    quarantined = [r for r in records if r.get("quarantine")]
    ineligible=[r for r in records if r.get('ineligible')]
    (output/'ineligible_issues.jsonl').write_text(''.join(json.dumps(r['ineligible'])+'\n' for r in ineligible),encoding='utf8')
    (output/"quarantined_issues.jsonl").write_text("".join(json.dumps(r["quarantine"])+"\n" for r in quarantined),encoding="utf8")
    (output / "pending_issues.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in pending), encoding="utf8")
    ids = [list(r["identity"]) for r in records]
    baseline = {"raw_unique": len(records), "evaluated_unique": sum(r["valid"] for r in records), "pending_unique": len(pending),
                "quarantined_unique": len(quarantined),
                'ineligible_unique':len(ineligible),
                "identity_digest": hashlib.sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest(),
                "pending_identity_digest": hashlib.sha256(json.dumps([r["identity"] for r in pending], separators=(",", ":")).encode()).hexdigest(),
                "duplicate_instances": sum(len(r["provenance"]) - 1 for r in records),
                "integrity_errors": len(data["errors"]), "benchmark_exclusions": data["excluded"],
                "processing_failures": data["failures"],
                "status": "FAILED" if data["errors"] else "PARTIAL" if pending else "BACKLOG_COMPLETE"}
    assert baseline["raw_unique"] == baseline["evaluated_unique"] + baseline["pending_unique"] + baseline["quarantined_unique"]+baseline['ineligible_unique']
    write(output / "backlog_baseline.json", baseline)
    write(output / "inventory_errors.json", data["errors"])
    rows, lists = [], defaultdict(list)
    for repo in data["repos"].values():
        items = [r for r in records if r["identity"][0] == repo["repo_id"]]
        observed = {p["instance_id"] for item in items for p in item["provenance"]}
        reports = [s["report"] for s in repo["states"] if "report" in s
                   and {r["instance_id"] for r in s.get("rows",[])} >= observed
                   and s.get("prs_inspected",s["report"].get("prs_inspected",0)) >= repo["inspected"]]
        inspected = max(repo["inspected"], len(repo["audits"]))
        status = "completed_scope" if reports else "partial" if repo["paths"] else "unstarted"
        evaluated = sum(r["valid"] for r in items)
        quarantine_count = sum(bool(r.get("quarantine")) for r in items)
        ineligible_count=sum(bool(r.get('ineligible')) for r in items)
        rows.append({"repo_id": repo["repo_id"], "repo": repo["repo"], "url": repo["url"], "raw": len(items),
                     "evaluated": evaluated, "pending": len(items) - evaluated - quarantine_count-ineligible_count, "quarantined": quarantine_count,'ineligible':ineligible_count,
                     "selected": sum(r["identity"] in selected_ids for r in items) if selected else "",
                     "prs_inspected": inspected, "collection_status": status,
                     "collection_stop_reason": ";".join(sorted({r.get("stop_reason", "legacy_bounded_scope") for r in reports})),
                     "all_history_complete": all(r.get("all_history_complete", False) for r in reports) if reports else False,
                     "evaluation_status": 'complete_with_exclusions' if ineligible_count and evaluated+quarantine_count+ineligible_count==len(items) else "complete_with_quarantine" if quarantine_count and evaluated+quarantine_count==len(items) else "complete" if evaluated == len(items) else "pending", "provenance": json.dumps(repo["paths"])})
        lists[{"completed_scope": "completed", "partial": "partial", "unstarted": "unstarted"}[status]].append(repo["repo"])
        if inspected: lists["inspected"].append(repo["repo"])
        if items: lists["repos_with_issues"].append(repo["repo"])
        if reports and not items: lists["no_eligible"].append(repo["repo"])
    fields = ["repo_id", "repo", "url", "raw", "evaluated", "pending", "quarantined",'ineligible', "selected", "prs_inspected", "collection_status",
              "collection_stop_reason", "all_history_complete", "evaluation_status", "provenance"]
    for name in ("inventory.csv", "crawled_repositories.csv"):
        with (output / name).open("w", encoding="utf8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields); w.writeheader(); w.writerows(rows)
    for name in ("completed", "partial", "inspected", "repos_with_issues", "no_eligible", "unstarted"):
        file = name if name == "repos_with_issues" else name + "_repositories"
        (output / (file + ".txt")).write_text("".join(n + "\n" for n in sorted(lists[name])), encoding="utf8")
    return baseline


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--raw", required=True); p.add_argument("--output", required=True)
    p.add_argument("--candidates"); p.add_argument("--selected")
    a = p.parse_args()
    result = build_inventory(a.raw, a.output, a.candidates, a.selected)
    print(json.dumps(result, indent=2))
    return 1 if result["integrity_errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
