#!/usr/bin/env python3
"""Aggregate by stable repository ID and issue number, never by path count."""
import argparse,csv,gzip,json,hashlib
from collections import Counter
from pathlib import Path
from master_navigation_v2 import dump,load,rankbin,canonical_key,manifest_check
from navigation_resume import selected_rows, CONFIG_KEYS
def summarize(root,out,expected,selected=None):
    from build_repository_inventory import scan, build_inventory
    root,out=Path(root).resolve(),Path(out).resolve()
    if root==out or root in out.parents:raise ValueError("report output must be outside raw")
    data=scan(root)
    out.mkdir(parents=True,exist_ok=True)
    repo_reports=[]
    for repo in data["repos"].values():
        reports=[s["report"] for s in repo["states"] if "report" in s]
        repo_reports.append(reports[0] if reports else {"repo":repo["repo"],"status":"partial_collection",
                            "prs_inspected":repo["inspected"],"rejections":{}})
    raw_issues=[r["row"] for r in data["records"]]
    errors=list(data["errors"])+list(data["failures"])
    rows=[]
    for rec in data["records"]:
        if rec["valid"]:
            r=load(rec["issue_dir"]/"result.json")
            r["artifact_path"]=str((rec["issue_dir"]/"result.json").relative_to(root))
            rows.append(r)
    unique=rows
    duplicates=[p for r in data["records"] for p in r["provenance"][1:]]
    deferred=[load(p/"shard_deferred.json") for p in data["roots"] if (p/"shard_deferred.json").exists()]
    timed_out=[p/"shard_timeout.json" for p in data["roots"] if (p/"shard_timeout.json").exists()]
    manifests=data["roots"]
    multi=[r for r in unique if r.get("multihop_eligible")]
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
    present={c["shard_index"] for c in data["configs"]}
    if len(present)!=len(data["configs"]):raise ValueError("duplicate shard indexes; report each batch separately")
    if any(c["shard_count"]!=expected for c in data["configs"]):raise ValueError("expected shard count conflicts with protocol")
    missing=sorted(set(range(expected))-present)
    backlog=[load(p/"backlog_status.json") for p in data["roots"] if (p/"backlog_status.json").exists()]
    quarantined = sum(bool(r.get("quarantine")) for r in data["records"])
    ineligible=sum(bool(r.get('ineligible')) for r in data['records'])
    result.update(backlog_pending=n-len(unique)-quarantined-ineligible,quarantined_unique=quarantined,ineligible_unique=ineligible,missing_shards=missing,benchmark_excluded=data["excluded"],
                  canonical_selected=sum(bool(r.get("canonical")) and r.get("enumeration_complete",False) for r in unique),
                  selection_materialized=False,selected_unique_issues=None,selected_paths=None,informative_training_issues=None,
                  status="FAILED" if errors else "PARTIAL" if missing or n!=len(unique)+quarantined+ineligible or result["incomplete_shards"] else "COMPLETE",
                  backlog_status=backlog)
    if selected:
        selection=load(Path(selected)/"summary.json")
        with (Path(selected)/"selected_issues.csv").open(encoding="utf8",newline="") as f:
            selected_rows_index=list(csv.DictReader(f))
        valid_ids={(str(r["repo_id"]),int(r["issue_number"])) for r in unique}
        selected_ids={(r["repo_id"],int(r["issue_number"])) for r in selected_rows_index}
        if not selected_ids<=valid_ids or len(selected_ids)!=selection["selected_unique_issues"]:
            raise ValueError("selected view does not match raw canonical evaluations")
        result.update({k:selection[k] for k in ("selected_unique_issues","selected_paths","informative_training_issues",
                      "canonical_hop_distribution","case_distribution","integrity_errors")})
        result["selection_materialized"]=True
    build_inventory(root,out/"inventory",selected=selected)
    dump(out/"summary.json",result)
    for name,data in {"all_issues":rows,"unique_issues":unique,"case1_all":direct,"case1_top1":[r for r in direct if r["target_rank"]==1],"case1_multihop":[r for r in multi if r["case"]=="case1_direct"],"case2_multihop":[r for r in multi if r["case"]=="case2_forward"],"case3_reverse_reachable":[r for r in c3 if r["reverse_reachable"]],"case3_unreachable":[r for r in c3 if not r["reverse_reachable"]],"case3_graph_diagnostics":c3,"multihop_candidates":multi,"multihop_1000":multi[:1000],"duplicates":duplicates,"errors":errors}.items():
        with (out/(name+".jsonl")).open("w",encoding="utf8") as f:
            for r in data:f.write(json.dumps(r,ensure_ascii=False)+"\n")
        fields=["repo","issue_number","issue_url","pr_url","base_commit","target","case","target_rank","best_ancestor_rank","nearest_top10_distance","reverse_reachable","raw_paths","multihop_eligible","informative_states","diagnostics","canonical","multihop","artifact_path"]
        with (out/(name+".csv")).open("w",encoding="utf8",newline="") as f:
            w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore");w.writeheader()
            for r in data:w.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()})
    print(json.dumps(result,indent=2))
    return result
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--root",required=True);p.add_argument("--output",required=True)
    p.add_argument("--expected-shards",type=int,default=20);p.add_argument("--selected")
    a=p.parse_args(); result=summarize(Path(a.root),Path(a.output),a.expected_shards,a.selected)
    if result["status"]=="FAILED":raise SystemExit(1)
