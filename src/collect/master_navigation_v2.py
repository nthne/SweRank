#!/usr/bin/env python3
"""Master dataset v2. Structural labels are proxies, not verified causes."""
import argparse, ast, csv, gzip, hashlib, json, os, re, subprocess, tempfile
from collections import Counter, defaultdict, deque
from pathlib import Path
from datetime import datetime, timezone
from et1_single_root_paths import single_root, fixing_issues, code_checkout, is_source, is_test, MODEL
from sample_sweloc import api, RateLimitDeferred
from collect_all_pr_functions import source_at, diff_lines
from typed_call_graph import collect_repo_v2
from navigation_graph import adjacency, distance_to_targets
from build_benchmark_exclusions import BENCHMARKS

H=4
K=10
SCHEMA="master-v2"
def stamp(): return datetime.now(timezone.utc).isoformat()
def digest(x): return hashlib.sha256(x).hexdigest()
def key(*x): return digest(json.dumps(x,sort_keys=True).encode())
def dump(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    t=p.with_suffix(p.suffix+".tmp"); t.write_text(json.dumps(x,ensure_ascii=False,indent=2)); t.replace(p)
def load(p): return json.loads(p.read_text())
def append(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    with p.open("a",encoding="utf8") as f: f.write(json.dumps(x,ensure_ascii=False)+"\n")
def readlines(p):
    if p.exists():
        with p.open(encoding="utf8") as f:
            for l in f:
                if l.strip(): yield json.loads(l)
def stream_pages(path,token,max_pages):
    for page in range(1,max_pages+1):
        sep="&" if "?" in path else "?"
        batch=api(f"{path}{sep}per_page=100&page={page}",token)
        if not isinstance(batch,list): raise ValueError("expected list")
        yield from batch
        if len(batch)<100:return
def rankbin(r):
    if r is None:return "unranked"
    for k,n in [(1,"1"),(5,"2-5"),(10,"6-10"),(20,"11-20"),(50,"21-50"),(100,"51-100")]:
        if r<=k:return n
    return ">100"
def manifest_check(m):
    if m.get("policy")!="fail_closed_repository_level_exclusion" or not m.get("excluded_repos"):raise ValueError("invalid exclusions")
    actual={s.get("dataset") for s in m.get("sources",[]) if s.get("revision") and s.get("rows",0)>0 and s.get("repositories",0)>0}
    if not set(BENCHMARKS)<=actual:raise ValueError("missing required benchmark sources")
    return set(m["excluded_repos"])
def simple_paths(target,inc,depth):
    def walk(rev,seen):
        yield list(reversed(rev))
        if len(rev)-1>=depth:return
        for u in sorted(inc.get(rev[-1],())):
            if u not in seen:yield from walk(rev+[u],seen|{u})
    yield from walk([target],{target})
def canonical_key(p):return (p["entry_rank"],p["hops"],p["nodes"])
def analyze(target,symbols,edges,ranked,raw_depth=8,emit=lambda p:None,instance_id="",repo="",sha="",limit=0):
    # Inference graph mirrors production retrieval; full graph is retained separately.
    all_out,all_inc=adjacency(edges)
    prod=set(n for n,s in symbols.items() if is_source(s.path))
    pe=[e for e in edges if e["source"] in prod and e["target"] in prod]
    out,inc=adjacency(pe)
    rank={n:i+1 for i,(n,_) in enumerate(ranked)}
    if target not in rank:return {"case":"target_missing","target_rank":None,"enumeration_complete":False}
    d=distance_to_targets([target],inc,max_hops=len(symbols))
    df=distance_to_targets([target],all_inc,max_hops=len(symbols))
    tr=rank[target]; top={n for n,r in rank.items() if r<=K}
    ancestors=[n for n in d if n!=target and n in rank]
    bounded=[n for n in ancestors if d[n]<=H]
    reach=[n for n in bounded if n in top]
    case="case1_direct" if tr<=K else "case2_forward" if reach else "case3_no_topk_path"
    best=min(bounded,key=rank.get,default=None); best_any=min(ancestors,key=rank.get,default=None)
    counts=Counter(); canonical=None; multi=None; total=0; complete=True
    for nodes in simple_paths(target,all_inc,raw_depth):
        if limit and total>=limit:complete=False;break
        entry=nodes[0]; hops=len(nodes)-1; er=rank.get(entry)
        prod_path=all(n in prod for n in nodes)
        inference=prod_path and er is not None and er<=K
        eligible=hops>0 and hops<=H and inference and (case=="case2_forward" or (case=="case1_direct" and er<tr))
        p={"path_id":key(instance_id,nodes),"instance_id":instance_id,"repo":repo,"base_commit":sha,"target":target,"nodes":nodes,"hops":hops,"entry_rank":er,"target_rank":tr,"case":case,"entry_type":"direct" if not hops else "ET1" if inference else "existing_test_teacher" if is_test(symbols[entry].path) else "reverse_auxiliary","oracle_only":not inference,"canonical_eligible":eligible,"shortest":hops==df.get(entry),"production_path":prod_path,"function_links":[f"https://github.com/{repo}/blob/{sha}/{symbols[n].path}#L{symbols[n].start_line}-L{symbols[n].end_line}" for n in nodes]}
        emit(p);total+=1;counts[str(hops)]+=1
        if eligible and (canonical is None or canonical_key(p)<canonical_key(canonical)):canonical=p
        if eligible and hops>=2 and hops==d.get(entry) and (multi is None or canonical_key(p)<canonical_key(multi)):multi=p
    # Distinguish actual reachability from a hypothesized missing edge.
    top_dist=min((d[n] for n in ancestors if n in top),default=None)
    diag=[]
    if case=="case3_no_topk_path":
        if bounded:diag.append("retrieval_miss")
        if top_dist is not None and top_dist>H:diag.append("depth_limit")
        if not inc.get(target):diag.append("no_incoming_production_edge")
        if not all_inc.get(target):diag.append("no_incoming_full_edge")
        if not bounded and not diag:diag.append("no_bounded_ancestor")
    return {"case":case,"target_rank":tr,"target_rank_bin":rankbin(tr),"best_ancestor_rank":rank.get(best),"best_ancestor_any_rank":rank.get(best_any),"best_ancestor_distance":d.get(best),"best_ancestor_rank_bin":rankbin(rank.get(best)),"nearest_top10_distance":top_dist,"reverse_reachable":bool(ancestors),"reverse_reachable_within4":bool(bounded),"reverse_reachable_full_graph":len(df)>1,"reverse_ancestor_count":len(ancestors),"incoming_production":len(inc.get(target,())),"incoming_full":len(all_inc.get(target,())),"diagnostics":diag,"raw_paths":total,"hop_counts":dict(counts),"enumeration_complete":complete,"canonical":canonical,"multihop":multi,"multihop_eligible":bool(multi) and complete}
def decision_rows(p,symbols,edges,ranked):
    out,inc=adjacency(edges); ranks={n:i+1 for i,(n,_) in enumerate(ranked)}; scores=dict(ranked)
    prod={n for n,s in symbols.items() if is_source(s.path)}
    po,pi=adjacency([e for e in edges if e["source"] in prod and e["target"] in prod])
    d=distance_to_targets([p["target"]],pi,max_hops=len(symbols))
    for i,u in enumerate(p["nodes"][:-1]):
        state=key(p["instance_id"],u, p["nodes"][:i+1]); features=[]; labels=[]
        for v in sorted(po.get(u,())):
            if v in p["nodes"][:i+1]:continue
            features.append({"function":v,"rank":ranks.get(v),"similarity":scores.get(v),"in_degree":len(pi.get(v,())),"out_degree":len(po.get(v,()))})
            dv=d.get(v); label=1 if dv is not None and dv==d.get(u,0)-1 else 0 if dv is None else None
            labels.append({"function":v,"label":label,"teacher_distance":dv})
        yield {"state_id":state,"instance_id":p["instance_id"],"current":u,"prefix":p["nodes"][:i+1],"candidates":features},{"state_id":state,"candidates":labels,"label_type":"static_proxy"}
def repo_collect(repo,a,excluded,root):
    token=os.environ["GITHUB_TOKEN"]
    meta=api("/repos/"+repo,token)
    full=meta["full_name"].lower()
    if repo in excluded or full in excluded:return [],{"repo":repo,"status":"benchmark_overlap"}
    if meta.get("fork") or meta.get("archived") or meta.get("disabled") or meta.get("language")!="Python" or not meta.get("has_issues") or meta.get("stargazers_count",0)<a.min_stars or meta.get("size",0)>a.max_size_kb:
        return [],{"repo":repo,"status":"quality_gate","canonical_repo":full}
    dump(root/"repository.json",meta); checkpoint=root/"collection_progress.json"
    previous=load(checkpoint) if checkpoint.exists() else {}
    rows=previous.get("rows",[]);counts=Counter(previous.get("rejections",{}));inspected=previous.get("prs_inspected",0)
    done=set(previous.get("processed_prs",[]))
    def save_progress():
        dump(checkpoint,{"rows":rows,"rejections":dict(counts),"prs_inspected":inspected,"processed_prs":sorted(done),"repo":full})
    for pr in stream_pages("/repos/"+full+"/pulls?state=closed&sort=updated&direction=desc",token,a.pr_pages):
        nums=fixing_issues(pr,full)
        if not pr.get("merged_at") or not nums or pr["number"] in done:continue
        if inspected>=a.max_prs or len(rows)>=a.max_issues_per_repo:break
        rec={"repo":full,"pr_number":pr["number"],"pr":pr,"issue_numbers":nums}
        row_start=len(rows)
        try:
            detail=api(f"/repos/{full}/pulls/{pr['number']}",token)
            files=list(stream_pages(f"/repos/{full}/pulls/{pr['number']}/files",token,30))
            rec["files"]=files; rec["pr_detail"]=detail
            if len(files)!=detail.get("changed_files") or len(files)>=3000:raise ValueError("incomplete_file_list")
            for f in files:
                if is_source(f["filename"]):
                    old,new=diff_lines(f.get("patch",""))
                    if len(old)!=f.get("deletions") or len(new)!=f.get("additions"):raise ValueError("incomplete_patch")
            target,reason=single_root(files,lambda n:source_at(full,pr["base"]["sha"],n,token),lambda n:source_at(full,pr["head"]["sha"],n,token))
            if not target:raise ValueError(reason)
            for num in nums:
                issue=api(f"/repos/{full}/issues/{num}",token)
                if issue.get("state")!="closed" or "pull_request" in issue:continue
                query=((issue.get("title") or "")+"\n"+(issue.get("body") or "")).strip()
                if not query:continue
                cutoff=pr.get("created_at")
                # updated_at includes closure/comments; conservative flag, not proof of text edits.
                time_risk=not cutoff or not issue.get("created_at") or issue["created_at"]>cutoff or not issue.get("updated_at") or issue["updated_at"]>cutoff
                row={"instance_id":key(full,num,pr["number"],pr["base"]["sha"]),"repo":full,"repo_id":meta["id"],"issue_number":num,"pr_number":pr["number"],"issue_url":issue["html_url"],"pr_url":pr["html_url"],"base_commit":pr["base"]["sha"],"head_commit":pr["head"]["sha"],"target":target,"query":query,"issue":issue,"pr_created_at":cutoff,"pr_merged_at":pr["merged_at"],"temporal_risk":time_risk,"text_history_verified":False,"groundtruth":"single_existing_modified_function_proxy","link_evidence":"closing_keyword","bugfix_review":"unverified","test_changed":any(is_test(f["filename"]) for f in files)}
                rows.append(row)
            rec["status"]="accepted_proxy"
        except RateLimitDeferred:
            del rows[row_start:]
            save_progress()
            raise
        except Exception as e:rec["status"]="rejected";rec["reason"]=str(e);counts[str(e).split(":")[0]]+=1
        done.add(pr["number"]);inspected+=1
        append(root/"pr_audit.jsonl",rec)
        save_progress()
    return rows,{"repo":full,"status":"eligible" if rows else "no_single_root_issue","prs_inspected":inspected,"issues":len(rows),"rejections":dict(counts)}
def snapshot(root,sha,dest):
    dest.mkdir(parents=True,exist_ok=True); p=dest/(sha+".tar.gz")
    if not p.exists():
        t=p.with_suffix(".tmp")
        with t.open("wb") as f:subprocess.run(["git","-C",str(root),"archive","--format=tar.gz",sha],stdout=f,check=True,timeout=300)
        t.replace(p)
    with p.open("rb") as f:checksum=hashlib.file_digest(f,"sha256").hexdigest()
    return {"file":p.name,"sha256":checksum,"bytes":p.stat().st_size,"commit":sha,"format":"git archive; excludes submodule contents"}
def diagnostics(root,target,symbols,edges,stats):
    name=target.rsplit("/",1)[-1]; known={e["source"] for e in edges if e["target"]==target}; hits=[]
    for n,s in symbols.items():
        if n==target or n in known:continue
        try:
            import textwrap
            tree=ast.parse(textwrap.dedent(s.source))
            for call in ast.walk(tree):
                if isinstance(call,ast.Call) and (getattr(call.func,"id",None)==name or getattr(call.func,"attr",None)==name):
                    hits.append({"caller":n,"line":s.start_line+call.lineno-1,"expression":ast.unparse(call.func),"status":"name_match_unresolved_not_proof"})
        except (SyntaxError,ValueError):pass
    return {"suspected_call_sites":hits,"external_entrypoint":stats.get("v2_external_entrypoints",{}).get(target),"parse_errors":stats.get("parse_errors"),"graph_completeness":"not_proven"}
def encode_bounded(model, texts, prompt_name=None):
    """Preserve full input; avoid quadratic attention allocations from long padded batches."""
    import numpy as np
    import gc
    import torch
    if not texts:return np.empty((0,0))
    # Single-sequence batches for long inputs; short batches grouped by token length.
    prefix=model.prompts.get(prompt_name,"") if prompt_name else ""
    lengths=[len(model.tokenizer(prefix+s,truncation=True,max_length=model.max_seq_length)["input_ids"]) for s in texts]
    order=sorted(range(len(texts)),key=lambda i:lengths[i])
    result=[None]*len(texts)
    pos=0
    while pos<len(order):
        n=lengths[order[pos]]
        cap=16 if n<=256 else 8 if n<=512 else 2 if n<=1024 else 1
        # Also constrain padding by the longest sequence in the actual batch.
        batch=order[pos:pos+cap]
        while len(batch)>1 and (lengths[batch[-1]]>1024 or len(batch)*lengths[batch[-1]]**2>2*1024**2):
            batch=batch[:-1]
        kwargs={"batch_size":len(batch),"normalize_embeddings":True,"show_progress_bar":False}
        if prompt_name:kwargs["prompt_name"]=prompt_name
        try:
            with torch.inference_mode(): vectors=model.encode([texts[i] for i in batch],**kwargs)
        except (RuntimeError,MemoryError) as exc:
            if len(batch)==1 or not any(x in str(exc).lower() for x in ("memory","alloc","oom")):raise
            gc.collect()
            batch=batch[:1];kwargs["batch_size"]=1
            with torch.inference_mode():vectors=model.encode([texts[batch[0]]],**kwargs)
        for i,v in zip(batch,vectors):result[i]=np.asarray(v,dtype=np.float32)
        pos+=len(batch)
    return np.stack(result)

def main():
    p=argparse.ArgumentParser()
    for n in ["repos-file","exclusions","output","model-revision"]:p.add_argument("--"+n,required=True)
    for n,v in [("shard-index",0),("shard-count",1),("max-prs",200),("max-issues-per-repo",100),("pr-pages",20),("min-stars",100),("max-size-kb",150000),("max-functions",15000),("raw-depth",8),("path-safety-limit",0),("embedding-max-tokens",2048)]:p.add_argument("--"+n,type=int,default=v)
    a=p.parse_args(); assert 0<=a.shard_index<a.shard_count and a.raw_depth>=H
    m=load(Path(a.exclusions));excluded=manifest_check(m)
    repos=sorted({s.strip().lower() for s in Path(a.repos_file).read_text().splitlines() if s.strip() and not s.startswith("#")})
    dest=Path(a.output);dest.mkdir(parents=True,exist_ok=True);dump(dest/"config.json",{"schema":SCHEMA,**vars(a),"goal_multihop_issues":1000,"model":MODEL});dump(dest/"exclusions.json",m)
    from sentence_transformers import SentenceTransformer
    import numpy as np
    model=SentenceTransformer(MODEL,revision=a.model_revision,trust_remote_code=True)
    # On CPU, a full 8192-token attention matrix may exceed runner RAM even at batch 1.
    # Keep full raw source/query, explicitly report embedding token budget; do not silently truncate.
    original_model_max_tokens=model.max_seq_length
    model.max_seq_length=min(original_model_max_tokens,a.embedding_max_tokens)
    with tempfile.TemporaryDirectory() as tmp:
        for repo in repos[a.shard_index::a.shard_count]:
            rd=dest/"repos"/repo.replace("/","__");rd.mkdir(parents=True,exist_ok=True)
            if (rd/"complete.json").exists() and not any(p.parent.joinpath("result.json").exists() is False for p in rd.glob("issues/*/error.json")):continue
            try:
                if (rd/"collection.json").exists():c=load(rd/"collection.json"); rows,report=c["rows"],c["report"]
                else:rows,report=repo_collect(repo,a,excluded,rd);dump(rd/"collection.json",{"rows":rows,"report":report})
                seen=set()
                for row in sorted(rows,key=lambda x:(x["issue_number"],x.get("pr_merged_at") or "",x["pr_number"])):
                    identity=(row["repo_id"],row["issue_number"])
                    if identity in seen:
                        append(rd/"duplicate_issue_prs.jsonl",{"instance_id":row["instance_id"],"issue_number":row["issue_number"],"pr_number":row["pr_number"],"reason":"earliest_merged_pr_selected_for_evaluation"})
                        continue
                    seen.add(identity)
                    d=rd/"issues"/row["instance_id"];d.mkdir(parents=True,exist_ok=True)
                    if (d/"result.json").exists():continue
                    dump(d/"issue.json",row)
                    try:
                        root=code_checkout(row["repo"],row["base_commit"],Path(tmp))
                        snap=snapshot(root,row["base_commit"],rd/"snapshots");dump(d/"snapshot.json",snap)
                        symbols,edges,stats=collect_repo_v2(root,max_source_chars=10**9)
                        dump(d/"graph.json",{"nodes":[s.public() for s in symbols.values()],"edges":edges,"stats":stats})
                        ids=sorted(n for n,s in symbols.items() if is_source(s.path))
                        if len(ids)>a.max_functions:raise ValueError("corpus_too_large")
                        if not ids:raise ValueError("empty_corpus")
                        docs=[symbols[n].path+"\n"+symbols[n].qualname+"\n"+symbols[n].source for n in ids]
                        emb=encode_bounded(model,docs)
                        q=encode_bounded(model,[row["query"]],prompt_name="query")[0]
                        ranked=sorted(zip(ids,(np.asarray(emb)@np.asarray(q)).tolist()),key=lambda x:(-x[1],x[0]))
                        dump(d/"ranking.json",ranked)
                        fr={}
                        for n,s in ranked:fr[symbols[n].path]=max(s,fr.get(symbols[n].path,-2))
                        dump(d/"file_ranking.json",sorted(fr.items(),key=lambda x:(-x[1],x[0])))
                        with (d/"paths.jsonl.gz").open("wb") as raw:
                            with gzip.GzipFile(fileobj=raw,mode="wb",mtime=0) as f:
                                result=analyze(row["target"],symbols,edges,ranked,a.raw_depth,lambda x:f.write((json.dumps(x,ensure_ascii=False)+"\n").encode()),row["instance_id"],row["repo"],row["base_commit"],a.path_safety_limit)
                        result.update({"instance_id":row["instance_id"],"repo":row["repo"],"repo_id":row["repo_id"],"issue_number":row["issue_number"],"issue_url":row["issue_url"],"pr_url":row["pr_url"],"target":row["target"],"base_commit":row["base_commit"],"graph_stats":stats,"nodes":len(symbols),"edges":len(edges),"edge_types":dict(Counter(e["type"] for e in edges)),"query_tokens":len(model.tokenizer(model.prompts.get("query","")+row["query"],truncation=False)["input_ids"]),"model_max_tokens":model.max_seq_length,"original_model_max_tokens":original_model_max_tokens,"embedding_policy":"length_bucketed_cpu_2048_default","source_truncated_for_embedding":sum(len(model.tokenizer(doc,truncation=False)["input_ids"])>model.max_seq_length for doc in docs),"temporal_risk":row["temporal_risk"],"text_history_verified":False,"groundtruth_review":"unverified"})
                        if result["case"] in ("case3_no_topk_path","target_missing"):result["graph_diagnostics"]=diagnostics(root,row["target"],symbols,edges,stats)
                        if result.get("multihop"):
                            feats=[]; labels=[]
                            for f,l in decision_rows(result["multihop"],symbols,edges,ranked):feats.append(f);labels.append(l)
                            dump(d/"decision_features.json",feats);dump(d/"teacher_labels.json",labels)
                            result["informative_states"]=sum(any(c["label"]==1 for c in l["candidates"]) and any(c["label"]==0 for c in l["candidates"]) for l in labels)
                        dump(d/"result.json",result)
                        (d/"error.json").unlink(missing_ok=True)
                        print("ISSUE",repo,row["issue_number"],result["case"],result.get("raw_paths",0),result.get("multihop_eligible",False),flush=True)
                    except Exception as e:dump(d/"error.json",{"instance_id":row["instance_id"],"error":str(e),"timestamp":stamp()});print("ISSUE ERROR",repo,row["issue_number"],str(e),flush=True)
                    finally:
                        import gc
                        gc.collect()
                dump(rd/"complete.json",{**report,"issue_errors":sum(1 for p in rd.glob("issues/*/error.json") if not p.parent.joinpath("result.json").exists())})
            except RateLimitDeferred as e:
                dump(rd/"api_deferred.json",{"repo":repo,"reason":str(e),"timestamp":stamp()})
                dump(dest/"shard_deferred.json",{"repo":repo,"reason":str(e),"timestamp":stamp(),"status":"incomplete_api_budget"})
                print("SHARD DEFERRED",repo,str(e),flush=True)
                break
            except Exception as e:dump(rd/"repo_error.json",{"repo":repo,"error":str(e)})
if __name__=="__main__":main()
