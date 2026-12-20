#!/usr/bin/env python3
"""Master dataset v2. Structural labels are proxies, not verified causes."""
import argparse, ast, csv, gzip, hashlib, json, os, re, subprocess, tempfile, time
from collections import Counter, defaultdict, deque
from pathlib import Path
from datetime import datetime, timezone
from et1_single_root_paths import single_root, fixing_issues, code_checkout, is_source, is_test, MODEL
from sample_sweloc import api, RateLimitDeferred
from collect_all_pr_functions import source_at, diff_lines
from typed_call_graph import collect_repo_v2
from navigation_graph import adjacency, distance_to_targets
from build_benchmark_exclusions import BENCHMARKS
from navigation_resume import candidates, candidate_digest, compatible, validate_result, selected_rows
from navigation_progress import Progress
from navigation_exclusions import validate_manifest
from navigation_quarantine import maybe_quarantine, validate_quarantine
from local_env import load_local_env
from navigation_scope import excluded_target

_progress=None
def track(stage,**details):
    if _progress is not None:_progress.update(stage,**details)

H=4
K=10
SCHEMA="master-v2"
def stamp(): return datetime.now(timezone.utc).isoformat()
def digest(x): return hashlib.sha256(x).hexdigest()
def key(*x): return digest(json.dumps(x,sort_keys=True).encode())
def dump(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    t=p.with_suffix(p.suffix+".tmp"); t.write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding="utf8"); t.replace(p)
def load(p): return json.loads(p.read_text(encoding="utf8"))
def append(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    with p.open("a",encoding="utf8") as f: f.write(json.dumps(x,ensure_ascii=False)+"\n")
def readlines(p):
    if p.exists():
        with p.open(encoding="utf8") as f:
            for l in f:
                if l.strip(): yield json.loads(l)
def stream_pages(path,token,max_pages,cache=None):
    for page in range(1,max_pages+1):
        sep="&" if "?" in path else "?"
        url=f"{path}{sep}per_page=100&page={page}"
        cached=cache/(key(url)+".json") if cache else None
        batch=load(cached) if cached and cached.exists() else api(url,token)
        if not isinstance(batch,list): raise ValueError("expected list")
        if cached and not cached.exists():dump(cached,batch)
        yield from batch
        if len(batch)<100:return
def rankbin(r):
    if r is None:return "unranked"
    for k,n in [(1,"1"),(5,"2-5"),(10,"6-10"),(20,"11-20"),(50,"21-50"),(100,"51-100")]:
        if r<=k:return n
    return ">100"
def manifest_check(m):
    return validate_manifest(m)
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
    if target not in rank:
        scope = excluded_target(target)
        if scope is None or target in symbols:
            return {"case":"target_missing","target_rank":None,"enumeration_complete":False}
        # Historical collection admitted a path that the frozen graph deliberately skips.
        # Complete this diagnostic with zero paths; it can never supply a selected sample.
        return {"case":"target_missing", "target_rank":None, "target_rank_bin":"missing",
                "best_ancestor_rank":None, "best_ancestor_any_rank":None, "best_ancestor_distance":None,
                "best_ancestor_rank_bin":"missing", "nearest_top10_distance":None,
                "reverse_reachable":False, "reverse_reachable_within4":False,
                "reverse_reachable_full_graph":False, "reverse_ancestor_count":0,
                "incoming_production":0, "incoming_full":0,
                "diagnostics":["target_excluded_by_graph_scope"], "graph_scope_exclusion":scope,
                "raw_paths":0, "hop_counts":{}, "enumeration_complete":True,
                "canonical":None, "multihop":None, "multihop_eligible":False}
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
def validate_patch_files(files,detail):
    """The collection and screening handoff share the same completeness checks."""
    if len(files)!=detail.get("changed_files") or len(files)>=3000:raise ValueError("incomplete_file_list")
    for f in files:
        if is_source(f["filename"]):
            old,new=diff_lines(f.get("patch",""))
            if len(old)!=f.get("deletions") or len(new)!=f.get("additions"):raise ValueError("incomplete_patch")

def repo_collect(repo,a,excluded,root,*,request=None,page_reader=None,source_reader=None,pr_records=None,metadata=None,token=None):
    # Screening supplies frozen pages and a budgeted cache client; validation stays shared.
    screened_client=None
    if request is None and (root/"screening_handoff.json").exists():
        from screening_common import ScreeningClient,RequestBudget
        screened_client=ScreeningClient(root,RequestBudget(10000,7200,root/"pilot_api_attempts.json",cumulative=True),token=token)
        request,page_reader,source_reader=screened_client.request,screened_client.pages,screened_client.source
        metadata=load(root/"repository.json")
        if str(metadata["id"])!=str(load(root/"screening_handoff.json")["repo_id"]):raise ValueError("screening handoff identity changed")
    request=request or api;page_reader=page_reader or stream_pages;source_reader=source_reader or source_at
    token=os.environ["GITHUB_TOKEN"] if token is None else token
    meta=metadata if metadata is not None else request("/repos/"+repo,token)
    full=meta["full_name"].lower()
    dump(root/"repository.json",meta)
    if repo in excluded or full in excluded or (hasattr(excluded,"matches") and excluded.matches(meta["id"],repo,full)):return [],{"repo":repo,"status":"benchmark_overlap"}
    dump(root/"repository.json",meta)
    if meta.get("fork") or meta.get("archived") or meta.get("disabled") or meta.get("language")!="Python" or not meta.get("has_issues") or meta.get("stargazers_count",0)<a.min_stars or meta.get("size",0)>a.max_size_kb:
        return [],{"repo":repo,"status":"quality_gate","canonical_repo":full}
    dump(root/"repository.json",meta); checkpoint=root/"collection_progress.json"
    # GitHub now permits disabling Pull Requests independently of Issues.
    # Only a fresh, live streaming collection with explicit metadata evidence
    # can be skipped; preserve partial audits/cached pages and frozen PR inputs.
    if (os.getenv("SWERANK_STREAMING") and meta.get("has_pull_requests") is False
            and screened_client is None and pr_records is None
            and not any((root/name).exists() for name in
                        ("collection_progress.json","pr_audit.jsonl","pr_pages","issues","snapshots","screening_handoff.json"))):
        print("REPO SKIPPED",full,"pull_requests_disabled",flush=True)
        return [],{"repo":full,"canonical_repo":full,"status":"pull_requests_disabled",
                   "stop_reason":"github_metadata_has_pull_requests_false",
                   "prs_inspected":0,"issues":0,"all_history_complete":False}
    previous=load(checkpoint) if checkpoint.exists() else {}
    rows=previous.get("rows",[]);counts=Counter(previous.get("rejections",{}));inspected=previous.get("prs_inspected",0)
    done=set(previous.get("processed_prs",[]))
    def unique_count():
        return len({(r.get("repo_id",meta["id"]),r.get("issue_number",r["instance_id"])) for r in rows})
    def save_progress():
        dump(checkpoint,{"rows":rows,"rejections":dict(counts),"prs_inspected":inspected,"processed_prs":sorted(done),"repo":full})
        track("collect_prs",repo=full,prs_inspected_repo=inspected,accepted_rows_repo=len(rows))
    def source(sha,name):
        cached=root/"source_cache"/(key(full,sha,name)+".json")
        if cached.exists():return load(cached)["text"]
        text=source_reader(full,sha,name,token);dump(cached,{"text":text});return text
    if screened_client is not None:
        from screen_repository_prs import observe_prs
        observed,_=observe_prs({"repo":full},screened_client,a.pr_pages)
        screened_client.frozen_prs={f"/repos/{full}/pulls/{p['number']}":p for p in observed if p.get("merged_at")}
    else:
        observed=pr_records if pr_records is not None else page_reader("/repos/"+full+"/pulls?state=closed&sort=updated&direction=desc",token,a.pr_pages,root/"pr_pages")
    for pr in observed:
        nums=fixing_issues(pr,full)
        if not pr.get("merged_at") or not nums or pr["number"] in done:continue
        if inspected>=a.max_prs or unique_count()>=a.max_issues_per_repo:break
        rec={"repo":full,"pr_number":pr["number"],"pr":pr,"issue_numbers":nums}
        row_start=len(rows)
        try:
            detail=request(f"/repos/{full}/pulls/{pr['number']}",token)
            files=list(page_reader(f"/repos/{full}/pulls/{pr['number']}/files",token,30))
            rec["files"]=files; rec["pr_detail"]=detail
            validate_patch_files(files,detail)
            target,reason=single_root(files,lambda n:source(pr["base"]["sha"],n),lambda n:source(pr["head"]["sha"],n))
            if not target:raise ValueError(reason)
            if excluded_target(target):raise ValueError("target_outside_graph_scope")
            for num in nums:
                if unique_count()>=a.max_issues_per_repo:break
                issue=request(f"/repos/{full}/issues/{num}",token)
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
        except Exception as e:
            if re.match(r"GitHub (network error|API (?:401|5\d\d))",str(e)):
                del rows[row_start:];save_progress();raise RateLimitDeferred(str(e)) from e
            rec["status"]="rejected";rec["reason"]=str(e);counts[str(e).split(":")[0]]+=1
        done.add(pr["number"]);inspected+=1
        rec["rows"]=rows[row_start:]
        append(root/"pr_audit.jsonl",rec)
        save_progress()
    save_progress()
    stop="quota_reached" if unique_count()>=a.max_issues_per_repo else "max_prs" if inspected>=a.max_prs else "page_budget_or_history_end"
    return rows,{"repo":full,"status":"eligible" if rows else "no_single_root_issue","prs_inspected":inspected,"issues":unique_count(),"rejections":dict(counts),"stop_reason":stop,"all_history_complete":False}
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
        gpu = str(getattr(model, "device", "cpu")).startswith("cuda")
        cap = (64 if n<=256 else 32 if n<=512 else 8 if n<=1024 else 2) if gpu else (16 if n<=256 else 8 if n<=512 else 2 if n<=1024 else 1)
        cap = min(cap, int(os.getenv("SWERANK_EMBED_BATCH", str(cap))))
        # Bound padded attention; GPU uses larger conservative batches with OOM fallback.
        batch=order[pos:pos+cap]
        while len(batch)>1 and (len(batch)*lengths[batch[-1]]**2>(8 if gpu else 2)*1024**2 or (not gpu and lengths[batch[-1]]>1024)):
            batch=batch[:-1]
        kwargs={"batch_size":len(batch),"normalize_embeddings":True,"show_progress_bar":False}
        if prompt_name:kwargs["prompt_name"]=prompt_name
        while True:
            retry = False
            try:
                with torch.inference_mode(): vectors=model.encode([texts[i] for i in batch],**kwargs)
            except (RuntimeError,MemoryError) as exc:
                if len(batch)==1 or not any(x in str(exc).lower() for x in ("memory","alloc","oom")):raise
                retry = True
            if not retry:break
            gc.collect()
            if gpu:torch.cuda.empty_cache()
            batch=batch[:max(1,len(batch)//2)];kwargs["batch_size"]=len(batch)
        for i,v in zip(batch,vectors):result[i]=np.asarray(v,dtype=np.float32)
        pos+=len(batch)
    return np.stack(result)

def encode_cached(model,texts,cache,revision,prompt_name=None):
    """Exact-text float32 embeddings, committed in small batches across issues and restarts."""
    import sqlite3
    import numpy as np
    from contextlib import closing
    cache=Path(cache);cache.mkdir(parents=True,exist_ok=True)
    context={"revision":revision,"model":MODEL,"tokens":model.max_seq_length,
             "prompts":model.prompts,"default_prompt":getattr(model,"default_prompt_name",None),
             "prompt_name":prompt_name,"normalized":True,"dtype":"float32","version":1}
    device=str(getattr(model,"device","cpu"))
    if os.getenv("SWERANK_STREAMING"):
        import torch
        context.update(device=device,torch_version=torch.__version__,tf32=False,version=2)
    ids=[key(context,text) for text in texts];result=[None]*len(texts);missing={}
    with closing(sqlite3.connect(cache/"vectors.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, data BLOB, sha TEXT)")
        for i,k in enumerate(ids):
            record=db.execute("SELECT data, sha FROM vectors WHERE key=?",(k,)).fetchone()
            if record and digest(record[0])==record[1] and len(record[0])%4==0:
                vector=np.frombuffer(record[0],dtype=np.float32).copy()
                if vector.size and np.isfinite(vector).all():result[i]=vector;continue
            missing.setdefault(k,[]).append(i)
        keys=list(missing)
        hits=len(texts)-sum(map(len,missing.values()))
        print("EMBEDDING START",hits,"hits",len(keys),"new",flush=True)
        track("embedding",embedding={"total":len(texts),"cache_hits":hits,"new_total":len(keys),"new_completed":0,"prompt":prompt_name})
        step=64 if device.startswith("cuda") else 16
        for start in range(0,len(keys),step):
            batch=keys[start:start+step]
            vectors=encode_bounded(model,[texts[missing[k][0]] for k in batch],prompt_name)
            for k,v in zip(batch,vectors):
                v=np.asarray(v,dtype=np.float32);data=v.tobytes()
                db.execute("INSERT OR REPLACE INTO vectors VALUES (?,?,?)",(k,data,digest(data)))
                for i in missing[k]:result[i]=v
            db.commit()
            track("embedding",embedding={"total":len(texts),"cache_hits":hits,"new_total":len(keys),"new_completed":min(start+step,len(keys)),"prompt":prompt_name})
            if not os.getenv("SWERANK_STREAMING") or start+step>=len(keys) or start%(step*16)==0:
                print("EMBEDDING PROGRESS",min(start+step,len(keys)),"/",len(keys),"new",flush=True)
        print("EMBEDDING CACHE",len(texts)-sum(map(len,missing.values())),"hits",len(keys),"new",flush=True)
    return np.stack(result) if result else np.empty((0,0))

def source_snapshot(row,rd,d,tmp):
    """Prefer a checked immutable archive; never replace an unavailable SHA with HEAD."""
    import tarfile
    if (d/"snapshot.json").exists():
        snap=load(d/"snapshot.json")
        archive=rd/"snapshots"/Path(snap["file"]).name
        if (snap.get("commit")==row["base_commit"] and archive.exists()
                and archive.stat().st_size==snap.get("bytes")):
            with archive.open("rb") as stream:checksum=hashlib.file_digest(stream,"sha256").hexdigest()
            if checksum==snap.get("sha256"):
                root=tmp/("snapshot-"+checksum)
                if not root.exists():
                    root.mkdir()
                    with tarfile.open(archive) as tar:tar.extractall(root,filter="data")
                return root
        # Preserve the invalid manifest as evidence before an exact-SHA recovery.
        (d/"snapshot.json").replace(d/"invalid_snapshot.json")
        if archive.exists() and archive.name==row["base_commit"]+".tar.gz":
            # snapshot() must not adopt a known corrupt archive under a fresh checksum.
            archive.replace(archive.with_name(archive.name+".invalid-"+key(snap)[:12]))
    return code_checkout(row["repo"],row["base_commit"],tmp)


def cached_graph(root,rd,sha):
    from types import SimpleNamespace
    extractor=key(*[digest(Path(__file__).with_name(n).read_bytes().replace(b"\r\n",b"\n"))
                    for n in ("typed_call_graph.py","navigation_graph.py")])
    cache=rd/"graph_cache"/(key(sha,extractor)+".json")
    if cache.exists():
        graph=load(cache)
        payload={k:graph[k] for k in ("nodes","edges","stats")}
        if graph.get("checksum")==key(payload):
            return {n["id"]:SimpleNamespace(**n) for n in graph["nodes"]},graph["edges"],graph["stats"]
    symbols,edges,stats=collect_repo_v2(root,max_source_chars=10**9)
    payload={"nodes":[s.public() for s in symbols.values()],"edges":edges,"stats":stats}
    dump(cache,{**payload,"checksum":key(payload),"base_commit":sha,"extractor":extractor})
    return symbols,edges,stats


def run_backlog(dest,a,pending=None,evaluator=None):
    """Evaluate only saved canonical instances; collection state is never completed here."""
    from build_repository_inventory import scan, pending_record
    evaluator=evaluator or evaluate_issue
    dest=Path(dest).resolve()
    data=scan(dest)
    if data["errors"]:raise ValueError("inventory integrity errors: "+json.dumps(data["errors"]))
    if a.embedding_max_tokens!=2048:raise ValueError("backlog requires the frozen 2048-token protocol")
    graph_hash=digest(Path(__file__).with_name("typed_call_graph.py").read_bytes().replace(b"\r\n",b"\n"))
    if any(c.get("graph_sha256",graph_hash)!=graph_hash for c in data["configs"]):
        raise ValueError("restored graph implementation mismatch")
    records=[r for r in data["records"] if not r["valid"] and not r.get("quarantine")]
    if pending is not None:
        frozen=pending if isinstance(pending,list) else list(readlines(Path(pending)))
        wanted={tuple(map(str,p["identity"])):p for p in frozen}
        if len(wanted)!=len(frozen):raise ValueError("duplicate pending identity")
        current={tuple(map(str,r["identity"])):r for r in data["records"]}
        if not wanted.keys()<=current.keys():raise ValueError("pending identity missing from restored raw")
        for ident,p in wanted.items():
            if p["row"]!=current[ident]["row"]:raise ValueError("pending manifest frozen input mismatch")
        records=[r for r in records if tuple(map(str,r["identity"])) in wanted]
    raw_digest=key([(r["identity"],r["row"]["instance_id"]) for r in data["records"]])
    previous=load(dest/"backlog_status.json") if (dest/"backlog_status.json").exists() else {}
    initial=previous.get("initial_instances",[]) if previous.get("raw_identity_digest")==raw_digest else []
    if not initial:initial=[r["row"]["instance_id"] for r in records]
    completed=sum((r["valid"] or bool(r.get("quarantine"))) and r["row"]["instance_id"] in initial for r in data["records"])
    status={"scope":"evaluation_backlog","status":"PARTIAL","backlog_initial":len(initial),
            "initial_instances":initial,"raw_identity_digest":raw_digest,
            "backlog_completed":completed,"backlog_remaining":len(initial)-completed,"backlog_failed":0,"failures":[]}
    dump(dest/"backlog_status.json",status)
    model=None;completed_this_attempt=0
    with tempfile.TemporaryDirectory() as tmp:
        for rec in records:
            if getattr(a,"max_new_issues",0) and completed_this_attempt>=a.max_new_issues:break
            row,d=rec["row"],rec["issue_dir"]
            d.mkdir(parents=True,exist_ok=True)
            track("issue_start",repo=row["repo"],issue_number=row["issue_number"],instance_id=row["instance_id"])
            if (d/"result.json").exists():(d/"result.json").replace(d/"invalid_result.json")
            try:
                model=evaluator(row,rec["repo_dir"],a,model,Path(tmp))
                valid,reason=validate_result(d,a.embedding_max_tokens)
                quarantined=validate_quarantine(d,a.max_functions)[0]
                if not valid and not quarantined:raise ValueError(reason)
                status["backlog_completed"]+=1
                completed_this_attempt+=1
                if not quarantined:(d/"error.json").unlink(missing_ok=True)
                track("issue_complete",**{k:v for k,v in status.items() if k.startswith("backlog_")})
            except Exception as exc:
                failure={"identity":list(rec["identity"]),"instance_id":row["instance_id"],"error":str(exc),"retryable":True}
                status["failures"].append(failure);status["backlog_failed"]+=1
                dump(d/"error.json",failure)
                track("issue_error",error=str(exc)[:300])
            status["backlog_remaining"]=status["backlog_initial"]-status["backlog_completed"]
            dump(dest/"backlog_status.json",status)
    # Include pending outside an optional manifest in the final completeness claim.
    final=scan(dest)
    status["backlog_quarantined"]=sum(bool(r.get("quarantine")) for r in final["records"])
    remaining=[r for r in final["records"] if not r["valid"] and not r.get("quarantine")]
    status["pending_total"]=len(remaining)
    status["status"]="FAILED" if status["backlog_failed"] else "PARTIAL" if remaining else "BACKLOG_COMPLETE"
    dump(dest/"backlog_status.json",status)
    (dest/"backlog_retry.jsonl").write_text("".join(json.dumps(pending_record(r,dest))+"\n" for r in remaining),encoding="utf8")
    track("backlog_complete" if status["status"]=="BACKLOG_COMPLETE" else "backlog_incomplete",**status)
    return status


def evaluate_issue(row,rd,a,model,tmp):
    import numpy as np
    d=rd/"issues"/row["instance_id"]
    d.mkdir(parents=True,exist_ok=True)
    if (d/"issue.json").exists() and load(d/"issue.json")!=row:
        raise ValueError("refusing to change frozen issue input")
    dump(d/"issue.json",row)
    track("checkout")
    root=source_snapshot(row,rd,d,Path(tmp))
    track("snapshot")
    if not (d/"snapshot.json").exists():
        snap=snapshot(root,row["base_commit"],rd/"snapshots");dump(d/"snapshot.json",snap)
    track("graph")
    symbols,edges,stats=cached_graph(root,rd,row["base_commit"])
    track("graph_ready",graph_nodes=len(symbols),graph_edges=len(edges))
    dump(d/"graph.json",{"nodes":[{k:v for k,v in vars(s).items() if k!="imports"} for s in symbols.values()],"edges":edges,"stats":stats})
    ids=sorted(n for n,s in symbols.items() if is_source(s.path))
    if len(ids)>a.max_functions:
        maybe_quarantine(d,a.max_functions)
        track("issue_quarantined",source_functions=len(ids),max_functions=a.max_functions)
        return model
    if not ids:raise ValueError("empty_corpus")
    if model is None:
        track("loading_model")
        from sentence_transformers import SentenceTransformer
        device=os.getenv("SWERANK_EMBED_DEVICE","cpu") if os.getenv("SWERANK_STREAMING") else "cpu"
        if device=="cuda":
            import torch
            if not torch.cuda.is_available():raise RuntimeError("CUDA explicitly requested but unavailable")
            torch.backends.cuda.matmul.allow_tf32=False
            torch.backends.cudnn.allow_tf32=False
        model=SentenceTransformer(MODEL,revision=a.model_revision,trust_remote_code=True,device=device)
        model.float()
        print("EMBEDDING DEVICE",model.device,flush=True)
        model._swerank_original_max_tokens=model.max_seq_length
        model.max_seq_length=min(model._swerank_original_max_tokens,a.embedding_max_tokens)
    docs=[symbols[n].path+"\n"+symbols[n].qualname+"\n"+symbols[n].source for n in ids]
    emb=encode_cached(model,docs,rd/"embedding_cache",a.model_revision)
    q=encode_cached(model,[row["query"]],rd/"embedding_cache",a.model_revision,prompt_name="query")[0]
    track("ranking")
    ranked=sorted(zip(ids,(np.asarray(emb)@np.asarray(q)).tolist()),key=lambda x:(-x[1],x[0]))
    dump(d/"ranking.json",ranked)
    fr={}
    for n,s in ranked:fr[symbols[n].path]=max(s,fr.get(symbols[n].path,-2))
    dump(d/"file_ranking.json",sorted(fr.items(),key=lambda x:(-x[1],x[0])))
    track("paths")
    with (d/"paths.jsonl.gz.tmp").open("wb") as raw:
        with gzip.GzipFile(fileobj=raw,mode="wb",mtime=0) as f:
            result=analyze(row["target"],symbols,edges,ranked,a.raw_depth,lambda x:f.write((json.dumps(x,ensure_ascii=False)+"\n").encode()),row["instance_id"],row["repo"],row["base_commit"],a.path_safety_limit)
    (d/"paths.jsonl.gz.tmp").replace(d/"paths.jsonl.gz")
    result.update({"instance_id":row["instance_id"],"repo":row["repo"],"repo_id":row["repo_id"],"issue_number":row["issue_number"],"issue_url":row["issue_url"],"pr_url":row["pr_url"],"target":row["target"],"base_commit":row["base_commit"],"graph_stats":stats,"nodes":len(symbols),"edges":len(edges),"edge_types":dict(Counter(e["type"] for e in edges)),"query_tokens":len(model.tokenizer(model.prompts.get("query","")+row["query"],truncation=False)["input_ids"]),"model_max_tokens":model.max_seq_length,"original_model_max_tokens":model._swerank_original_max_tokens,"embedding_policy":"length_bucketed_cpu_2048_default","source_truncated_for_embedding":sum(len(model.tokenizer(doc,truncation=False)["input_ids"])>model.max_seq_length for doc in docs),"temporal_risk":row["temporal_risk"],"text_history_verified":False,"groundtruth_review":"unverified"})
    if os.getenv("SWERANK_STREAMING"):
        import torch
        result.update(embedding_policy="length_bucketed_"+str(model.device)+"_2048_float32",embedding_device=str(model.device),embedding_torch_version=torch.__version__,embedding_tf32=False)
    if result["case"] in ("case3_no_topk_path","target_missing"):result["graph_diagnostics"]=diagnostics(root,row["target"],symbols,edges,stats)
    if result.get("multihop"):
        feats=[]; labels=[]
        for f,l in decision_rows(result["multihop"],symbols,edges,ranked):feats.append(f);labels.append(l)
        dump(d/"decision_features.json",feats);dump(d/"teacher_labels.json",labels)
        result["informative_states"]=sum(any(c["label"]==1 for c in l["candidates"]) and any(c["label"]==0 for c in l["candidates"]) for l in labels)
    dump(d/"result.json",result)

    valid,reason=validate_result(d,a.embedding_max_tokens)
    if not valid:
        (d/"result.json").replace(d/"invalid_result.json")
        raise ValueError("result validation failed: "+reason)
    return model


def config_for(a):
    return {"schema":SCHEMA,**vars(a),"goal_multihop_issues":1000,"model":MODEL,
            "goal_selected_unique_issues":1000,"selection_min_hops":1,"selection_max_hops":4,
            "candidate_digest":candidate_digest(a.repos_file),"protocol":"typed-v2-full-source-v1",
            "graph_sha256":digest(Path(__file__).with_name("typed_call_graph.py").read_bytes().replace(b"\r\n",b"\n"))}

def main():
    global _progress
    load_local_env()
    p=argparse.ArgumentParser()
    for n in ["repos-file","exclusions","output","model-revision"]:p.add_argument("--"+n,required=True)
    for n,v in [("shard-index",0),("shard-count",1),("max-prs",200),("max-issues-per-repo",100),("pr-pages",20),("min-stars",100),("max-size-kb",150000),("max-functions",15000),("raw-depth",8),("path-safety-limit",0),("embedding-max-tokens",2048)]:p.add_argument("--"+n,type=int,default=v)
    p.add_argument("--config-only",action="store_true")
    p.add_argument("--backlog-only",action="store_true")
    p.add_argument("--pending",help="Frozen inventory pending_issues.jsonl")
    p.add_argument("--max-new-issues",type=int,default=0)
    p.add_argument("--replay-instance",default="",help="Validation only: evaluate one frozen instance in an isolated output")
    a=p.parse_args(); assert 0<=a.shard_index<a.shard_count and a.raw_depth>=H
    if not a.config_only and not os.getenv("GITHUB_TOKEN"):
        p.error("Set GITHUB_TOKEN in the repository .env or terminal environment before crawling")
    from navigation_exclusions import Exclusions
    m=load(Path(a.exclusions));excluded=Exclusions([m])
    repos=candidates(a.repos_file)
    dest=Path(a.output);dest.mkdir(parents=True,exist_ok=True)
    config=config_for(a)
    if a.backlog_only and not (dest/"config.json").exists():
        raise ValueError("backlog mode requires a restored shard config")
    if (dest/"config.json").exists():
        old=load(dest/"config.json")
        if (not compatible(old,config) or old.get("candidate_digest")!=config["candidate_digest"]
                or old.get("graph_sha256",config["graph_sha256"])!=config["graph_sha256"]
                or old.get("protocol",config["protocol"])!=config["protocol"]):
            raise ValueError("output configuration mismatch; use a separate output directory")
    if not a.backlog_only:dump(dest/"config.json",config)
    dump(dest/"exclusions.json",m)
    if a.config_only:return
    _progress=Progress(dest,a.shard_index)
    if a.backlog_only:
        status=run_backlog(dest,a,a.pending)
        if status["status"]=="FAILED":raise SystemExit(1)
        return
    track("starting",repos_assigned=len(repos[a.shard_index::a.shard_count]))
    for marker in ("shard_deferred.json","shard_timeout.json","shard_complete.json"):
        (dest/marker).unlink(missing_ok=True)
    import numpy as np
    model=None;new_issues=0
    streaming = bool(os.getenv("SWERANK_STREAMING"))
    if streaming:
        from school_stream_control import boundary, archived_names, remove_scratch
        archived=archived_names()
    else:archived=set()
    with tempfile.TemporaryDirectory() as tmp:
        for repo_index,repo in enumerate(repos[a.shard_index::a.shard_count],1):
            if repo in archived:continue
            if streaming:
                # All previous repository file handles are closed at this boundary.
                for scratch in Path(tmp).iterdir():
                    remove_scratch(scratch)
                if boundary(dest, repo_index, repo):return
            if a.max_new_issues and new_issues>=a.max_new_issues:
                dump(dest/"shard_smoke.json",{"status":"bounded_smoke","new_issues":new_issues});return
            if repo in excluded:continue
            track("repository",repo=repo,repo_index=repo_index,issue_number=None,instance_id=None)
            rd=dest/"repos"/repo.replace("/","__");rd.mkdir(parents=True,exist_ok=True)
            if a.replay_instance and not (rd/"collection.json").exists():continue
            try:
                if (rd/"repository.json").exists():
                    meta=load(rd/"repository.json")
                    if excluded.matches(meta["id"],meta["full_name"]):continue
                if (rd/"collection.json").exists():c=load(rd/"collection.json"); rows,report=c["rows"],c["report"]
                else:
                    rows,report=repo_collect(repo,a,excluded,rd)
                    progress=load(rd/"collection_progress.json") if (rd/"collection_progress.json").exists() else {}
                    dump(rd/"collection.json",{**progress,"rows":rows,"report":report})
                (rd/"api_deferred.json").unlink(missing_ok=True);(rd/"repo_error.json").unlink(missing_ok=True)
                if report.get("canonical_repo",report.get("repo",repo)).lower() in excluded:continue
                if a.replay_instance:rows=[r for r in rows if r["instance_id"]==a.replay_instance]
                seen=set()
                for row in sorted(rows,key=lambda x:(x["issue_number"],x.get("pr_merged_at") or "~",x["pr_number"],x["instance_id"])):
                    identity=(row["repo_id"],row["issue_number"])
                    if identity in seen:
                        append(rd/"duplicate_issue_prs.jsonl",{"instance_id":row["instance_id"],"issue_number":row["issue_number"],"pr_number":row["pr_number"],"reason":"earliest_merged_pr_selected_for_evaluation"})
                        continue
                    seen.add(identity)
                    d=rd/"issues"/row["instance_id"];d.mkdir(parents=True,exist_ok=True)
                    if validate_result(d,a.embedding_max_tokens)[0]:
                        (d/"error.json").unlink(missing_ok=True)
                        print("RESUMED ISSUE",repo,row["issue_number"],flush=True);continue
                    if maybe_quarantine(d,a.max_functions):
                        track("issue_quarantined",repo=repo,issue_number=row["issue_number"])
                        print("QUARANTINED ISSUE",repo,row["issue_number"],"corpus_too_large; raw retained",flush=True)
                        continue
                    if a.max_new_issues and new_issues>=a.max_new_issues:
                        dump(dest/"shard_smoke.json",{"status":"bounded_smoke","new_issues":new_issues});return
                    track("issue_start",repo=row["repo"],issue_number=row["issue_number"],instance_id=row["instance_id"])
                    (d/"restored.json").unlink(missing_ok=True)
                    if (d/"result.json").exists():(d/"result.json").replace(d/"invalid_result.json")
                    try:
                        evaluation_wall,evaluation_cpu=time.monotonic(),time.process_time()
                        model=evaluate_issue(row,rd,a,model,tmp)
                        if validate_quarantine(d,a.max_functions)[0]:
                            print("QUARANTINED ISSUE",repo,row["issue_number"],"corpus_too_large; raw retained",flush=True)
                            continue
                        if (rd/"screening_handoff.json").exists():
                            dump(d/"evaluation_runtime.json",{"wall_seconds":time.monotonic()-evaluation_wall,"process_cpu_seconds":time.process_time()-evaluation_cpu})
                        result=load(d/"result.json")
                        new_issues+=1
                        track("issue_complete",new_issues_this_attempt=new_issues,case=result["case"],raw_paths=result.get("raw_paths",0))
                        (d/"error.json").unlink(missing_ok=True)
                        print("ISSUE",repo,row["issue_number"],result["case"],result.get("raw_paths",0),result.get("multihop_eligible",False),flush=True)
                    except Exception as e:
                        dump(d/"error.json",{"instance_id":row["instance_id"],"error":str(e),"timestamp":stamp()});print("ISSUE ERROR",repo,row["issue_number"],str(e),flush=True)
                        track("issue_error",error=str(e)[:300])
                    finally:
                        import gc
                        gc.collect()
                dump(rd/"complete.json",{**report,"issue_errors":sum(not validate_result(rd/"issues"/r["instance_id"],a.embedding_max_tokens)[0] and not validate_quarantine(rd/"issues"/r["instance_id"],a.max_functions)[0] for r in selected_rows(rows))})
            except RateLimitDeferred as e:
                dump(rd/"api_deferred.json",{"repo":repo,"reason":str(e),"timestamp":stamp()})
                dump(dest/"shard_deferred.json",{"repo":repo,"reason":str(e),"timestamp":stamp(),"status":"incomplete_api_budget"})
                print("SHARD DEFERRED",repo,str(e),flush=True)
                track("api_deferred",error=str(e)[:300])
                break
            except Exception as e:
                dump(rd/"repo_error.json",{"repo":repo,"error":str(e)})
                track("repo_error",error=str(e)[:300])
                print("REPO ERROR",repo,str(e),flush=True)
        else:
            errors=list(dest.glob("repos/*/repo_error.json"))+[p for p in dest.glob("repos/*/issues/*/error.json") if not validate_quarantine(p.parent,a.max_functions)[0]]
            incomplete=any(load(p).get("issue_errors",0) for p in dest.glob("repos/*/complete.json"))
            if not errors and not incomplete:dump(dest/"shard_complete.json",{"timestamp":stamp(),"new_issues":new_issues})
            track("shard_complete" if not errors and not incomplete else "shard_incomplete")
if __name__=="__main__":main()
