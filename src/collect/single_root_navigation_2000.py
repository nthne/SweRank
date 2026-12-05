#!/usr/bin/env python3
"""Single-root structural proxy dataset; never execute checked-out project code."""
import argparse, csv, json, os, tempfile, hashlib
from pathlib import Path
from collections import Counter, defaultdict
from et1_single_root_paths import crawl, code_checkout, is_source, MODEL
from navigation_graph import adjacency, shortest_paths, distance_to_targets
from typed_call_graph import collect_repo_v2

def write(path, rows):
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text("".join(json.dumps(x,ensure_ascii=False)+"\n" for x in rows),encoding="utf8")
    tmp.replace(path)

def read(path):
    return [json.loads(s) for s in path.read_text(encoding="utf8").splitlines() if s.strip()] if path.exists() else []

def make_paths(row, symbols, edges, ranked, max_hops=5, cap=12):
    target=row["target"]
    out,inc=adjacency(edges)
    edge_map={(e["source"],e["target"]):e for e in edges}
    rank={n:i+1 for i,(n,_) in enumerate(ranked)}
    score=dict(ranked)
    dist=distance_to_targets([target],inc,max_hops=len(symbols))
    top=[n for n,_ in ranked[:10]]
    et1=[n for n in top if 0<dist.get(n,999999)<=max_hops]
    case="case1_direct" if target in top else "case2_forward" if et1 else "case3_no_topk_path"
    def decisions(path):
        groups=[]
        for u in path[:-1]:
            candidates=[]
            for v in sorted(out.get(u,())):
                d=dist.get(v)
                label=1 if d is not None and d==dist[u]-1 else 0 if d is None else None
                candidates.append({"function":v,"rank":rank.get(v),"similarity":score.get(v),
                    "edge_type":edge_map[u,v].get("type"),"source":symbols[v].source,
                    "in_degree":len(inc.get(v,())),"out_degree":len(out.get(v,())),
                    "teacher_distance":d,"label":label})
            if any(x["label"]==1 for x in candidates) and any(x["label"]==0 for x in candidates):
                groups.append({"current":u,"current_source":symbols[u].source,"candidates":candidates})
        return groups
    pools=defaultdict(list)
    for n in sorted(dist,key=lambda n:(n not in et1,rank.get(n,10**9),n)):
        if n==target or dist[n]>max_hops or n not in rank:continue
        for seq in shortest_paths(n,target,out,max_hops=max_hops,max_paths=4):
            groups=decisions(seq)
            if not groups:continue
            key=hashlib.sha256(json.dumps([row["repo"],row["issue_number"],row["base_commit"],seq]).encode()).hexdigest()
            links=["https://github.com/"+row["repo"]+"/blob/"+row["base_commit"]+"/"+symbols[x].path+"#L"+str(symbols[x].start_line)+"-L"+str(symbols[x].end_line) for x in seq]
            pools[len(seq)-1].append({"path_id":key,"instance_id":row["instance_id"],"repo":row["repo"],
                "issue_number":row["issue_number"],"issue_url":row["issue_url"],"pr_url":row["pr_url"],
                "base_commit":row["base_commit"],"target":target,"case":case,"target_rank":rank[target],
                "entry_rank":rank[n],"entry_type":"ET1" if n in et1 else "reverse_auxiliary",
                "oracle_only":n not in et1,"auxiliary_for_evaluation":case!="case2_forward",
                "hops":len(seq)-1,"nodes":seq,"function_links":links,
                "edges":[edge_map[a,b] for a,b in zip(seq,seq[1:])],
                "decision_groups":groups,"query":row["query"],"label_type":"static_proxy"})
        if sum(map(len,pools.values()))>=cap*20:break
    selected=[]
    while len(selected)<cap and any(pools.values()):
        for h in sorted(pools,reverse=True):
            if pools[h] and len(selected)<cap:selected.append(pools[h].pop(0))
    return case,selected

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--repos-file",required=True);p.add_argument("--exclusions",required=True)
    p.add_argument("--output",required=True);p.add_argument("--shard-index",type=int,default=0)
    p.add_argument("--shard-count",type=int,default=1);p.add_argument("--max-prs",type=int,default=100)
    p.add_argument("--max-issues-per-repo",type=int,default=30);p.add_argument("--path-cap",type=int,default=12)
    p.add_argument("--min-stars",type=int,default=100);p.add_argument("--max-size-kb",type=int,default=150000)
    p.add_argument("--max-functions",type=int,default=9000);p.add_argument("--model-revision",default=None)
    a=p.parse_args()
    manifest=json.loads(Path(a.exclusions).read_text())
    if manifest.get("policy")!="fail_closed_repository_level_exclusion" or not manifest.get("sources"):raise SystemExit("Invalid exclusion manifest")
    excluded=set(manifest["excluded_repos"])
    repos=list(dict.fromkeys(s.strip().lower() for s in Path(a.repos_file).read_text().splitlines() if s.strip() and not s.startswith("#")))
    repos=repos[a.shard_index::a.shard_count]
    dest=Path(a.output);dest.mkdir(parents=True,exist_ok=True)
    from sentence_transformers import SentenceTransformer
    import numpy as np
    model=SentenceTransformer(MODEL,revision=a.model_revision,trust_remote_code=True)
    with tempfile.TemporaryDirectory() as tmp:
        for repo in repos:
            rd=dest/repo.replace("/","__");rd.mkdir(exist_ok=True)
            if (rd/"complete.json").exists():continue
            rows,paths,audit=[],[],[]
            try:
                rows,report=crawl(repo,a,excluded)
                audit.append(report)
                seen=set()
                for row in rows:
                    if row["issue_number"] in seen:continue
                    seen.add(row["issue_number"])
                    try:
                        root=code_checkout(repo,row["base_commit"],Path(tmp))
                        symbols,edges,stats=collect_repo_v2(root)
                        symbols={k:v for k,v in symbols.items() if is_source(v.path)}
                        edges=[e for e in edges if e["source"] in symbols and e["target"] in symbols]
                        if row["target"] not in symbols or len(symbols)>a.max_functions:raise ValueError("missing target or corpus too large")
                        ids=sorted(symbols)
                        docs=[symbols[k].path+"\n"+symbols[k].qualname+"\n"+symbols[k].source for k in ids]
                        d=model.encode(docs,batch_size=16,normalize_embeddings=True,show_progress_bar=False)
                        q=model.encode([row["query"]],prompt_name="query",normalize_embeddings=True,show_progress_bar=False)[0]
                        ranked=sorted(zip(ids,(np.asarray(d)@np.asarray(q)).tolist()),key=lambda x:(-x[1],x[0]))
                        case,got=make_paths(row,symbols,edges,ranked,cap=a.path_cap)
                        paths.extend(got)
                        audit.append({"instance_id":row["instance_id"],"case":case,"paths":len(got),"graph_stats":stats,"query_tokens":len(model.tokenizer(model.prompts.get("query","")+row["query"],truncation=False)["input_ids"]),"model_max_tokens":model.max_seq_length})
                    except Exception as exc:audit.append({"instance_id":row["instance_id"],"error":str(exc)})
                    write(rd/"paths.jsonl",paths);write(rd/"audit.jsonl",audit)
                write(rd/"issues.jsonl",rows);write(rd/"paths.jsonl",paths);write(rd/"audit.jsonl",audit)
                (rd/"complete.json").write_text(json.dumps({"repo":repo,"paths":len(paths),"issues":len(rows)}))
            except Exception as exc:
                audit.append({"repo":repo,"error":str(exc)});write(rd/"audit.jsonl",audit)
            print(repo,len(paths),flush=True)
if __name__=="__main__":main()
