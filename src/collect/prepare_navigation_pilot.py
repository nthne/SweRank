"""Freeze a reviewed 20--50 repository subset of an existing discovery input."""
import argparse
import hashlib
from pathlib import Path
import shutil
from navigation_resume import candidates,read,write
from navigation_exclusions import Exclusions,require_resolved


def prepare(frozen,manifest,output,input_run):
    frozen,manifest,output=Path(frozen),Path(manifest),Path(output)
    plan=read(manifest)
    parent=read(frozen/"batch.json")
    if str(plan["parent_input_run"])!=str(input_run):raise ValueError("pilot parent run mismatch")
    checksum=hashlib.sha256((frozen/"candidates.txt").read_bytes()).hexdigest()
    if checksum!=plan["parent_candidate_sha256"] or checksum!=parent["candidate_file_sha256"]:
        raise ValueError("pilot parent candidate checksum mismatch")
    rows=plan["repositories"]
    names=[r["repo"].lower() for r in rows]
    ids=[str(r["repo_id"]) for r in rows]
    if not 20<=len(rows)<=50 or len(set(names))!=len(rows) or len(set(ids))!=len(rows):
        raise ValueError("pilot must contain 20--50 distinct repository names and IDs")
    if not set(names)<=set(candidates(frozen/"candidates.txt")):
        raise ValueError("pilot repository is outside frozen discovery")
    if not plan["batch_id"].startswith("expansion-pilot-"):raise ValueError("invalid pilot batch ID")
    exclusions=read(frozen/"exclusions.json");require_resolved(exclusions);excluded=Exclusions([exclusions])
    if any(excluded.matches(r["repo_id"],r["repo"]) for r in rows):raise ValueError("pilot benchmark overlap")
    if output.exists():raise ValueError("pilot output must not exist")
    output.mkdir(parents=True)
    for name in ("exclusions.json","model_revision.txt"):
        shutil.copy2(frozen/name,output/name)
    payload="".join(name+"\n" for name in sorted(names)).encode()
    (output/"candidates.txt").write_bytes(payload)
    shutil.copy2(manifest,output/"pilot_manifest.json")
    write(output/"batch.json",{**parent,"batch_id":plan["batch_id"],"candidate_count":len(rows),
          "candidate_file_sha256":hashlib.sha256(payload).hexdigest(),"parent_input_run":str(input_run),
          "parent_candidate_sha256":checksum,"scope":"bounded_pilot","max_issues_per_repo":10})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("frozen","manifest","output","input-run"):p.add_argument("--"+name,required=True)
    a=p.parse_args();prepare(a.frozen,a.manifest,a.output,a.input_run)
