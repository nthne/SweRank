"""Observational screening calibration on completed repos, including zero yield."""
import csv
from collections import defaultdict
from pathlib import Path

def evidence_bucket(row):
    n=int(row.get("accepted_unique") or 0)
    return "0" if n==0 else "1-3" if n<=3 else "4-6" if n<=6 else "7-10"

def audit_screening(ranked, baseline, records, available):
    with (Path(baseline)/"inventory.csv").open(encoding="utf8",newline="") as f:
        inventory={str(r["repo_id"]):r for r in csv.DictReader(f)}
    counts=defaultdict(lambda: [0,0,0])
    for (rid,_), rec in records.items():
        c=counts[str(rid)];c[0]+=1;c[1]+=int(bool(rec["valid"]));c[2]+=int(bool(rec.get("selection")))
    def summarize(key):
        measured=defaultdict(list); remaining=defaultdict(int)
        for row in ranked:
            rid=str(row["repo_id"]); inv=inventory.get(rid,{})
            if inv.get("collection_status")=="completed_scope" and int(inv.get("pending") or 0)==0:
                measured[key(row)].append(counts[rid])
        for row in available:remaining[key(row)]+=1
        out={}
        for group in sorted(set(measured)|set(remaining)):
            values=measured[group];n=len(values)
            raw=sum(v[0] for v in values);ev=sum(v[1] for v in values);sel=sum(v[2] for v in values)
            rate=sel/n if n else None
            out[group]={"completed_repos":n,"zero_raw_repos":sum(v[0]==0 for v in values),
                        "raw":raw,"evaluated":ev,"selected":sel,
                        "raw_per_repo":raw/n if n else None,
                        "selected_per_repo":rate,"selected_per_evaluated":sel/ev if ev else None,
                        "remaining_repos":remaining[group],
                        "descriptive_projection":rate*remaining[group] if n>=20 else None}
        return out
    return {"schema":"screening-yield-audit-v1","scope":"completed repos in frozen ranking only",
            "remaining":len(available),"by_tier":summarize(lambda r:r.get("tier","Unknown")),
            "by_confirmed_raw":summarize(evidence_bucket),
            "by_tier_and_confirmed":summarize(lambda r:r.get("tier","Unknown")+"/"+evidence_bucket(r)),
            "limitations":["Ranked cohorts are not random; remaining yield may be lower.",
                           "Projection is descriptive, not a guaranteed lower bound.",
                           "At least 20 completed repositories required for a group projection."],
            "next_screening":["Measure issue-linked merged PR density and confirmed single-root yield before graph evaluation.",
                              "Calibrate selected per repo on stratified held-out cohorts, including zero-yield repos.",
                              "Compare cost per selected issue and 2-4-hop yield before changing ranking."]}
