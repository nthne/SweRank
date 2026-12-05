"""Read public Actions metadata every three minutes; no local GitHub credential required."""
import argparse
import json
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from navigation_resume import read, write

PATTERN = re.compile(r"progress-s(?P<shard>\d+)-e(?P<evaluated_unique>\d+)-n(?P<new_unique>\d+)-m(?P<multihop_unique>\d+)-r(?P<restored_unique>\d+)-a(?P<accepted_unique>\d+)-b(?P<embedding_completed>\d+)-z(?P<embedding_total>\d+)(?:-c(?P<canonical_selected>\d+)-p(?P<pending_unique>\d+))?-g(?P<stage>[a-z_]+)-t(?P<epoch>\d+)$")


def progress_from_artifacts(artifacts, previous=None):
    result = dict(previous or {})
    for artifact in artifacts:
        match = PATTERN.fullmatch(artifact["name"])
        if not match:
            continue
        data = {k:(v if k=="stage" else int(v or 0)) for k,v in match.groupdict().items()}
        shard = str(data["shard"])
        if data["epoch"] > result.get(shard,{}).get("epoch",0):
            data["artifact_id"] = artifact["id"]
            data["artifact_created_at"] = artifact["created_at"]
            result[shard] = data
    return result


def fetch(url):
    request = Request(url, headers={"Accept":"application/vnd.github+json", "User-Agent":"SweRank-progress-watcher"})
    with urlopen(request,timeout=35) as response:
        return json.load(response)


def observe(repository, run_id, output):
    output = Path(output)
    previous = read(output / "latest.json") if (output / "latest.json").exists() else {}
    if previous.get("run_id") != run_id:
        previous = {}
    base = f"https://api.github.com/repos/{repository}/actions/runs/{run_id}"
    jobs = fetch(base + "/jobs?per_page=100")["jobs"]
    artifacts = fetch(base + "/artifacts?per_page=100")["artifacts"]
    progress = progress_from_artifacts(artifacts, previous.get("shards"))
    crawl = [j for j in jobs if re.fullmatch(r"crawl \(\d+\)",j["name"])]
    finished = bool(jobs) and any(j["name"]=="aggregate" and j["status"]=="completed" for j in jobs) and all(j["status"]=="completed" for j in jobs)
    state = {"run_id":run_id,"url":f"https://github.com/{repository}/actions/runs/{run_id}",
             "observed_at":datetime.now(timezone.utc).isoformat(),"finished":finished,"shards":progress,
             "jobs":[{"id":j["id"],"name":j["name"],"status":j["status"],"conclusion":j.get("conclusion"),
                      "step":next((s["name"] for s in (j.get("steps") or []) if s["status"]=="in_progress"),None)} for j in jobs],
             "counts":{"running":sum(j["status"]=="in_progress" for j in crawl),
                       "queued":sum(j["status"]=="queued" for j in crawl),
                       "completed":sum(j["status"]=="completed" for j in crawl),"expected":20},
             "totals_observed":{k:sum(s.get(k,0) for s in progress.values()) for k in
                                ("accepted_unique","evaluated_unique","restored_unique","new_unique","multihop_unique","canonical_selected","pending_unique")},
             "metrics_shards_observed":len(progress),"poll_seconds":180}
    write(output / "latest.json",state)
    local = datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S UTC+07")
    lines = ["SweRank crawl tracking",state["url"],"Updated: "+local,
             "Shard status: "+json.dumps(state["counts"]),
             f"Metrics available for {len(progress)}/20 shards; totals cover only observed shards.",
             "Totals sum per-shard counts; the final quality report also deduplicates repository aliases across shards.",
             json.dumps(state["totals_observed"],sort_keys=True),"",
             "Shard | job status | stage | evaluated | restored | new | multihop | embedding new done/total | metric time"]
    by_shard = {int(re.search(r"\d+",j["name"])[0]):j for j in crawl}
    for shard in range(20):
        j,p = by_shard.get(shard,{}),progress.get(str(shard),{})
        lines.append(" | ".join(map(str,[shard,j.get("status","not started"),p.get("stage",j.get("step") or "-"),
                      p.get("evaluated_unique","-"),p.get("restored_unique","-"),p.get("new_unique","-"),
                      p.get("multihop_unique","-"),f"{p.get('embedding_completed','-')}/{p.get('embedding_total','-')}",
                      p.get("artifact_created_at","-")])))
    (output / "latest.txt").write_text("\n".join(lines)+"\n",encoding="utf8")
    with (output / "history.jsonl").open("a",encoding="utf8") as stream:
        stream.write(json.dumps(state)+"\n")
    print(json.dumps({"observed_at":state["observed_at"],"counts":state["counts"],"totals":state["totals_observed"],"finished":finished}),flush=True)
    return finished


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--repository",default="nthne/SweRank")
    p.add_argument("--run-id",type=int,required=True)
    p.add_argument("--output",required=True)
    p.add_argument("--once",action="store_true")
    a=p.parse_args()
    while True:
        delay=180
        try:
            done=observe(a.repository,a.run_id,a.output)
            if done or a.once:break
        except HTTPError as exc:
            print(f"WATCHER API {exc.code}; retaining last successful snapshot",flush=True)
            if exc.code in (403,429):delay=max(180,float(exc.headers.get("X-RateLimit-Reset",time.time()+300))-time.time()+5)
            if a.once:raise
        except (OSError,ValueError,KeyError) as exc:
            print("WATCHER RETRY",type(exc).__name__,str(exc)[:180],flush=True)
            if a.once:raise
        time.sleep(min(3700,delay))
