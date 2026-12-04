#!/usr/bin/env python3
"""Aggregate by stable repository ID and issue number, never by path count."""
import argparse,csv,gzip,json,hashlib
from collections import Counter
from pathlib import Path
from master_navigation_v2 import dump,load,rankbin,canonical_key,manifest_check
from navigation_resume import selected_rows, CONFIG_KEYS
def summarize(root,out,expected):
    out.mkdir(parents=True,exist_ok=True); rows=[]; errors=[]; raw_issues=[]; repo_reports=[]; duplicates=[]
    for p in root.rglob("collection.json"):
        c=load(p);repo_reports.append(c["report"]);raw_issues.extend(c["rows"])
    for p in root.rglob("collection_progress.json"):
        if not (p.parent/"collection.json").exists():
            c=load(p);raw_issues.extend(c["rows"])
            repo_reports.append({"repo":c["repo"],"status":"partial_collection","prs_inspected":c["prs_inspected"],"rejections":c["rejections"]})
    deferred=[load(p) for p in root.rglob("shard_deferred.json")]
    timed_out=list(root.rglob("shard_timeout.json"))
    configs=[load(p) for p in root.rglob("config.json")]
    protocols={tuple(c.get(k) for k in CONFIG_KEYS if k!="shard_index")+(c.get("candidate_digest"),c.get("protocol"),c.get("graph_sha256")) for c in configs}
    if len(protocols)>1:raise ValueError("incompatible shard configurations; report separately")
    for p in root.rglob("error.json"):errors.append(load(p))
    for p in root.rglob("repo_error.json"):errors.append(load(p))
    manifests=list(root.rglob("exclusions.json"))
    if not manifests:raise ValueError("no exclusions")
    excluded=set().union(*(manifest_check(load(p)) for p in manifests))
    for p in root.rglob("result.json"):
        r=load(p);r["artifact_path"]=str(p.relative_to(root));rows.append(r)
        if (p.parent/"issue.json").exists():raw_issues.append(load(p.parent/"issue.json"))
    if any(r["repo"].lower() in excluded for r in rows+raw_issues):raise ValueError("benchmark overlap")
    groups={}
    selected={r["instance_id"] for r in selected_rows(raw_issues)}
    for r in sorted(rows,key=lambda x:(x["repo_id"],x["issue_number"],x["instance_id"] not in selected,x["instance_id"])):
        k=(r["repo_id"],r["issue_number"])
        if k in groups:duplicates.append(r);continue
        groups[k]=r
    unique=list(groups.values()); multi=[r for r in unique if r.get("multihop_eligible")]
    multi.sort(key=lambda r:(r["case"]!="case2_forward",canonical_key(r["multihop"]),r["instance_id"]))
    direct=[r for r in unique if r["case"]=="case1_direct"]
    c3=[r for r in unique if r["case"]=="case3_no_topk_path"]
    rank=[r["target_rank"] for r in unique if r.get("target_rank") is not None]
    n=len({(r["repo_id"],r["issue_number"]) for r in raw_issues})
    hist=Counter(); hop=Counter()
    for r in rows:hop.update(r.get("hop_counts",{}))
    for r in unique:hist.update(r.get("diagnostics",[]))
    result={"schema":"master-v2","goal":1000,"unique_raw_issues":n,"unique_evaluated_issues":len(unique),"duplicate_evaluations":len(duplicates),"repos":len({r["repo_id"] for r in raw_issues}),"repo_reports":len(repo_reports),"repo_status":dict(Counter(r["status"] for r in repo_reports)),"prs_inspected":sum(r.get("prs_inspected",0) for r in repo_reports),"rejections":dict(sum((Counter(r.get("rejections",{})) for r in repo_reports),Counter())),"errors":len(errors),"error_types":dict(Counter(e.get("error","").split(":")[0] for e in errors)),"deferred_shards":len(deferred),"deferred_details":deferred,"cases":dict(Counter(r["case"] for r in unique)),"raw_paths":sum(r.get("raw_paths",0) for r in rows),"raw_hops":dict(hop),"incomplete_enumeration":sum(not r.get("enumeration_complete",False) for r in unique),"canonical_issues":sum(bool(r.get("canonical")) for r in unique),"multihop_issues":len(multi),"multihop_shortfall":max(0,1000-len(multi)),"multihop_case_counts":dict(Counter(r["case"] for r in multi)),"multihop_hops":dict(Counter(r["multihop"]["hops"] for r in multi)),"multihop_repo_counts":dict(Counter(r["repo"] for r in multi)),"informative_multihop_issues":sum(r.get("informative_states",0)>0 for r in multi),"case1_top1":sum(r["target_rank"]==1 for r in direct),"case1_exact_ranks":dict(Counter(str(r["target_rank"]) for r in direct)),"case3_reverse_reachable":sum(r["reverse_reachable"] for r in c3),"case3_reverse_unreachable":sum(not r["reverse_reachable"] for r in c3),"case3_reverse_within4":sum(r["reverse_reachable_within4"] for r in c3),"case3_full_graph_reverse":sum(r["reverse_reachable_full_graph"] for r in c3),"case3_target_rank_bins":dict(Counter(rankbin(r["target_rank"]) for r in c3)),"case3_best_ancestor_bins":dict(Counter(r["best_ancestor_rank_bin"] for r in c3)),"case3_diagnostics":dict(hist),"case3_suspected_missing_edges":sum(bool(r.get("graph_diagnostics",{}).get("suspected_call_sites")) for r in c3),"case3_external_entrypoints":sum(bool(r.get("graph_diagnostics",{}).get("external_entrypoint")) for r in c3),"target_rank_bins":dict(Counter(rankbin(x) for x in rank)),"acc":{str(k):sum(x<=k for x in rank)/len(rank) if rank else None for k in [1,5,10]},"mrr":sum(1/x for x in rank)/len(rank) if rank else None,"retrieval_metric_denominator":len(rank),"end_to_end_acc":{str(k):sum(x<=k for x in rank)/n if n else None for k in [1,5,10]},"embedding_token_budgets":dict(Counter(str(r.get("model_max_tokens","unknown")) for r in unique)),"source_functions_truncated_for_embedding":sum(r.get("source_truncated_for_embedding",0) for r in unique),"query_truncated":sum(r.get("query_tokens",0)>r.get("model_max_tokens",10**9) for r in unique),"parse_error_issues":sum(r.get("graph_stats",{}).get("parse_errors",0)>0 for r in unique),"temporal_risk":sum(r.get("temporal_risk",True) for r in unique),"verified_text_history":sum(r.get("text_history_verified",False) for r in unique),"verified_causal_groundtruth":0,"benchmark_overlap":0,"shards_present":len(manifests),"expected_shards":expected,"training_ready_verified":0}
    restored={p.parent.name for p in root.rglob("restored.json")}
    result.update({"timed_out_shards":len(timed_out),
                   "completed_shards":len(list(root.rglob("shard_complete.json"))),
                   "incomplete_shards":max(0,expected-len(list(root.rglob("shard_complete.json")))),
                   "restored_evaluations":sum(r["instance_id"] in restored for r in rows),
                   "new_evaluations":sum(r["instance_id"] not in restored for r in rows)})
    dump(out/"summary.json",result)
    for name,data in {"all_issues":rows,"unique_issues":unique,"case1_all":direct,"case1_top1":[r for r in direct if r["target_rank"]==1],"case1_multihop":[r for r in multi if r["case"]=="case1_direct"],"case2_multihop":[r for r in multi if r["case"]=="case2_forward"],"case3_reverse_reachable":[r for r in c3 if r["reverse_reachable"]],"case3_unreachable":[r for r in c3 if not r["reverse_reachable"]],"case3_graph_diagnostics":c3,"multihop_candidates":multi,"multihop_1000":multi[:1000],"duplicates":duplicates,"errors":errors}.items():
        with (out/(name+".jsonl")).open("w") as f:
            for r in data:f.write(json.dumps(r,ensure_ascii=False)+"\n")
        fields=["repo","issue_number","issue_url","pr_url","base_commit","target","case","target_rank","best_ancestor_rank","nearest_top10_distance","reverse_reachable","raw_paths","multihop_eligible","informative_states","diagnostics","canonical","multihop","artifact_path"]
        with (out/(name+".csv")).open("w",newline="") as f:
            w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore");w.writeheader()
            for r in data:w.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()})
    print(json.dumps(result,indent=2))
    return result
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--root",required=True);p.add_argument("--output",required=True);p.add_argument("--expected-shards",type=int,default=20);a=p.parse_args();summarize(Path(a.root),Path(a.output),a.expected_shards)
