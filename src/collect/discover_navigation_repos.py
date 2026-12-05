#!/usr/bin/env python3
"""Expand existing candidate pool through disjoint GitHub star bands; log truncation."""
import argparse,json,os,time
from pathlib import Path
from urllib.parse import urlencode
from sample_sweloc import api
from master_navigation_v2 import manifest_check,dump
def main():
    p=argparse.ArgumentParser();p.add_argument("--seed",required=True);p.add_argument("--exclusions",required=True);p.add_argument("--output",required=True);p.add_argument("--max-repos",type=int,default=3000);a=p.parse_args()
    excluded=manifest_check(json.loads(Path(a.exclusions).read_text()));token=os.environ["GITHUB_TOKEN"]; names={x.strip().lower() for x in Path(a.seed).read_text().splitlines() if x.strip() and not x.startswith("#")};audit=[]
    for lo,hi in [(10000,1000000),(5000,9999),(2000,4999),(1000,1999),(500,999),(300,499),(200,299),(100,199)]:
        if len(names-excluded)>=a.max_repos:break
        for page in range(1,11):
            q=f"language:Python fork:false archived:false stars:{lo}..{hi} size:1..150000"
            r=api("/search/repositories?"+urlencode({"q":q,"sort":"stars","order":"desc","per_page":100,"page":page}),token)
            if r.get("incomplete_results"):raise RuntimeError("incomplete repository discovery")
            items=r["items"];names.update(x["full_name"].lower() for x in items if not x.get("fork") and not x.get("archived") and x.get("has_issues"))
            audit.append({"query":q,"page":page,"total_count":r["total_count"],"returned":len(items)})
            if len(items)<100 or len(names-excluded)>=a.max_repos:break
            time.sleep(2.2)
    out=Path(a.output);out.write_text("\n".join(sorted(names-excluded))+"\n");dump(out.with_suffix(".json"),{"candidate_count":len(names-excluded),"queries":audit})
if __name__=="__main__":main()
