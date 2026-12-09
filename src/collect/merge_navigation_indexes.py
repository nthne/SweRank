"""Supplement a scoped resume with intact prior indexes, requiring monotonic evaluations."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from navigation_resume import CONFIG_KEYS,read,write


def indexes(root):
    found={}
    for path in sorted(Path(root).rglob("index.json")):
        index=read(path)
        shard=index["config"]["shard_index"]
        if shard in found:raise ValueError("duplicate shard index")
        payload=(path.parent/"instances.jsonl").read_bytes()
        if hashlib.sha256(payload).hexdigest()!=index["instances_sha256"]:
            raise ValueError("index checksum mismatch")
        rows=[json.loads(line) for line in payload.decode("utf8").splitlines() if line.strip()]
        found[shard]=(path,index,{(str(r["row"]["repo_id"]),int(r["row"]["issue_number"])):r for r in rows})
    return found


def supplement(current,previous):
    current,previous=Path(current).resolve(),Path(previous).resolve()
    if current==previous or current in previous.parents or previous in current.parents:
        raise ValueError("current and previous indexes must be separate directories")
    fresh,prior=indexes(current),indexes(previous)
    if not fresh:raise ValueError("no fresh resume indexes")
    events=[]
    for shard,(path,index,rows) in prior.items():
        if shard in fresh:
            _,new,after=fresh[shard]
            keys=(*CONFIG_KEYS,"candidate_digest","protocol","graph_sha256")
            if any(index["config"].get(k)!=new["config"].get(k) for k in keys):
                raise ValueError("resume index protocol mismatch")
            if rows.keys()!=after.keys():raise ValueError("scoped resume changed frozen identities")
            for identity,before in rows.items():
                record=after[identity]
                if before["row_sha256"]!=record["row_sha256"]:
                    raise ValueError("scoped resume changed a frozen row")
                if before["valid"] and (not record["valid"] or before.get("result")!=record.get("result")):
                    raise ValueError("scoped resume lost or changed a validated evaluation")
                if before.get("quarantine") and before["quarantine"] != record.get("quarantine"):
                    raise ValueError("scoped resume lost or changed an audited quarantine")
            events.append({"shard":shard,"source":"fresh_monotonic_resume"})
        else:
            destination=current/f"master-index-{shard}"
            if destination.exists():raise ValueError("index destination already exists")
            shutil.copytree(path.parent,destination)
            events.append({"shard":shard,"source":"prior_immutable_index"})
    write(current/"merge_provenance.json",events)
    return events


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--current",required=True);p.add_argument("--previous",required=True)
    a=p.parse_args();print(json.dumps(supplement(a.current,a.previous),indent=2))
