"""Disk-bounded Windows crawl. The server never restores offloaded archives."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from run import (HERE, ROOT, validate_batch, exclusive_run, execute, collector_command,
                 now, text_digest, git, remote_matches, load_local_env, progress_signature)
from navigation_resume import read
from sync_results import save as write
from offload import Remote, offload, completed, raw_size, GIB, BRANCH

LEGACY_SHA="b7acc0bd55d7de73dbee0d066bd7029d64a025c8"
# The initial Windows CPU bundle used the collector from fe99e92. The only
# collector change to LEGACY_SHA is the audited graph-scope target repair
# (6a7d4ec): preserve old valid results; old excluded targets are diagnosed.
LEGACY_INITIAL_SHA="fe99e9293466f420c4f790dc647ad8aac4c38b5d"
LEGACY_BASELINES=(LEGACY_SHA, LEGACY_INITIAL_SHA)
LEGACY_FILES=("src/collect/master_navigation_v2.py","src/collect/typed_call_graph.py")

def source_hash(ref,path):
    data=subprocess.check_output(["git","show",ref+":"+path],cwd=ROOT)
    return hashlib.sha256(data.replace(b"\r\n",b"\n")).hexdigest()

def make_protocol(config, runtime, device, torch_version, legacy_hashes=None):
    current={"config":config,"candidates_sha256":text_digest(HERE/"repositories.txt"),
             "exclusions_sha256":text_digest(HERE/"exclusions.json"),
             "collector_sha256":text_digest(ROOT/LEGACY_FILES[0]),
             "graph_sha256":text_digest(ROOT/LEGACY_FILES[1])}
    existing=runtime/"protocol.json"
    legacy=read(existing) if existing.exists() else None
    if legacy:
        # Match a complete audited pair; never mix a collector hash from one
        # revision with a graph hash from another, or relax frozen input checks.
        baselines = [(LEGACY_SHA, legacy_hashes)] if legacy_hashes is not None else [
            (ref, [source_hash(ref,p) for p in LEGACY_FILES]) for ref in LEGACY_BASELINES]
        matched = None
        mismatches = []
        for ref, hashes in baselines:
            expected={**current,"collector_sha256":hashes[0],"graph_sha256":hashes[1]}
            if legacy == expected:
                matched = ref
                break
            mismatches.append(ref[:7]+": "+", ".join(
                k for k in sorted(set(legacy)|set(expected)) if legacy.get(k)!=expected.get(k)))
        if matched is None:
            raise ValueError("Legacy checkpoint protocol differs from audited CPU baselines ("+
                             "; ".join(mismatches)+"). No migration/deletion performed.")
        print("LEGACY CPU BASELINE", matched, flush=True)
    elif any((runtime/"raw").glob("master-shard-*/repos/*")):
        raise ValueError("Existing raw data lacks the original protocol.json")
    return {"schema":"school-stream-v1","input":current,"legacy":legacy,
            "navigation_graph_sha256":text_digest(ROOT/"src/collect/navigation_graph.py"),
            "embedding_device":device,"torch_version":torch_version,
            "embedding_dtype":"float32","tf32":False,
            "legacy_results":"validated existing CPU results preserved; new results tagged by device",
            "source_commit":git(ROOT,"rev-parse","HEAD",capture=True)}

# Keep the original archive protocol for the narrowly scoped cleanup upgrade:
# previously published and pending batches require exact protocol equality.
CLEANUP_PREDECESSOR="8568f8a832384747490173c9689a616d56722d24"
CLEANUP_FILES={
    "src/collect/school_stream_control.py",
    "src/collect/master_navigation_v2.py",
    "server_crawl_5000/run.py",
    "server_crawl_5000/run_streaming.py",
    "tests/test_school_stream_cleanup.py",
}

# The next maintenance commit only changes atomic JSON writes and their tests.
# Keep both original 8568f8a archives and archives started at 99a1ddb readable.
LEDGER_PREDECESSOR="99a1ddb5b6ba1c28867e8bc50d7f558e6ebd5bbc"
LEDGER_FILES={
    "server_crawl_5000/sync_results.py",
    "server_crawl_5000/run_streaming.py",
    "tests/test_school_stream_cleanup.py",
}

# A later interrupted-upload repair changes only upload recovery, not crawl results.
UPLOAD_PREDECESSOR="7b1375e491b97e613668653f84efb798ce5fe5e9"
UPLOAD_FILES={
    "server_crawl_5000/offload.py",
    "server_crawl_5000/run_streaming.py",
    "tests/test_school_stream_cleanup.py",
}

# Transport retries use the same publication/checkpoint protocol.
NETWORK_PREDECESSOR="ed134c0c8e053d377b4a2c33f9fa6cabf466c6e5"

# Explicitly audit repositories with PRs disabled; preserve previously collected data.
PR_GATE_PREDECESSOR="3026ae70e0e73f4018476959fd7f7b02768a532e"
PR_GATE_FILES={
    "src/collect/master_navigation_v2.py",
    "server_crawl_5000/run_streaming.py",
    "tests/test_school_stream_cleanup.py",
}

def cleanup_upgrade_compatible(old, current):
    origin=old.get("source_commit")
    head=current["source_commit"]
    if origin not in (CLEANUP_PREDECESSOR, LEDGER_PREDECESSOR, UPLOAD_PREDECESSOR, NETWORK_PREDECESSOR, PR_GATE_PREDECESSOR) or head==origin:
        return False
    parent=git(ROOT,"rev-parse",head+"^",capture=True)
    if parent==CLEANUP_PREDECESSOR:
        if origin!=CLEANUP_PREDECESSOR:
            return False
        allowed=CLEANUP_FILES
    elif parent==LEDGER_PREDECESSOR:
        if origin not in (CLEANUP_PREDECESSOR, LEDGER_PREDECESSOR):
            return False
        allowed=LEDGER_FILES
    elif parent==UPLOAD_PREDECESSOR:
        if origin not in (CLEANUP_PREDECESSOR, LEDGER_PREDECESSOR, UPLOAD_PREDECESSOR):
            return False
        allowed=UPLOAD_FILES
    elif parent==NETWORK_PREDECESSOR:
        if origin not in (CLEANUP_PREDECESSOR, LEDGER_PREDECESSOR, UPLOAD_PREDECESSOR, NETWORK_PREDECESSOR):
            return False
        allowed=UPLOAD_FILES
    elif parent==PR_GATE_PREDECESSOR:
        allowed=PR_GATE_FILES
    else:
        return False
    changed=set(git(ROOT,"diff","--name-only",parent,head,capture=True).splitlines())
    if changed != allowed:
        return False
    # Do not accept uncommitted changes to tracked code or input.
    if subprocess.run(["git","diff","--quiet","HEAD","--"],cwd=ROOT).returncode:
        return False
    expected={**current,"source_commit":origin,
              "input":{**current["input"],"collector_sha256":source_hash(origin,LEGACY_FILES[0])}}
    return old==expected

def adopt(runtime, protocol, check=False):
    marker=runtime/"streaming_protocol.json"
    if marker.exists():
        old=read(marker)
        if old!=protocol:
            if not cleanup_upgrade_compatible(old,protocol):
                raise ValueError("Streaming protocol changed; restore original code/device before resume")
            record={"kind":"windows_cleanup_receipts_upload_recovery_network_retry_and_pr_gate","archive_protocol_commit":old["source_commit"],
                    "execution_commit":protocol["source_commit"],
                    "execution_collector_sha256":protocol["input"]["collector_sha256"]}
            if not check:
                write(runtime/"streaming_maintenance.json",record)
            print("STREAMING MAINTENANCE COMPATIBLE",record["execution_commit"],flush=True)
            return old
    elif not check:
        write(marker,protocol)
        print("CHECKPOINT MIGRATION", "legacy CPU retained" if protocol["legacy"] else "new run",flush=True)
    return protocol

def ledger(runtime):
    p=runtime/"offload_ledger.json"
    return read(p) if p.exists() else {"repos":{},"batches":[]}

def aggregate(rows):
    stats=Counter(); cases=Counter()
    for row in rows:
        stats.update({k:v for k,v in row["stats"].items() if k!="cases"})
        cases.update(row["stats"]["cases"])
    return {**dict(stats),"cases":dict(cases)}

def status(runtime, expected, config, final=False):
    l=ledger(runtime)
    local=completed(runtime,l,expected)
    # Live progress includes validated local repositories, not just archived ones.
    all_rows=list(l["repos"].values())+local
    missing=sorted(set(expected)-{r["name"] for r in all_rows})
    data={"status":"OFFLOAD_COMPLETE" if final and not missing and len(l["repos"])==len(expected) else "PARTIAL" if final else "RUNNING",
          "assigned":len(expected),"archived":len(l["repos"]),"local_valid":len(local),
          "missing":missing if final else None,"metrics":aggregate(all_rows),
          "batches":l["batches"],"raw_bytes":raw_size(runtime),
          "free_bytes":shutil.disk_usage(runtime).free,"updated_at":now()}
    write(runtime/"stream_status.json",data)
    print("GLOBAL",f"archived={data['archived']}/{data['assigned']}",
          "local_valid="+str(len(local)), "raw_GiB="+str(round(data["raw_bytes"]/GIB,2)),
          "free_GiB="+str(round(data["free_bytes"]/GIB,2)), "archived_metrics="+json.dumps(data["metrics"]),flush=True)
    return data

def preflight_cuda(device, model_revision, smoke=False):
    if sys.version_info[:2]!=(3,11):raise ValueError("Python 3.11 required")
    import torch
    import sentence_transformers
    if device=="cuda":
        if not torch.cuda.is_available():raise ValueError("CUDA unavailable. Run setup_cuda.ps1 and check driver.")
        torch.backends.cuda.matmul.allow_tf32=False
        torch.backends.cudnn.allow_tf32=False
        a=torch.ones((32,32),device="cuda"); assert (a@a).sum().item()==32768
        print("CUDA",torch.__version__,torch.version.cuda,torch.cuda.get_device_name(0),
              torch.cuda.get_device_capability(0),flush=True)
    if smoke:
        from sentence_transformers import SentenceTransformer
        m=SentenceTransformer("Salesforce/SweRankEmbed-Small",revision=model_revision,
                              trust_remote_code=True,device=device)
        m.float();m.max_seq_length=min(m.max_seq_length,2048)
        import numpy as np
        v=m.encode(["def f(): return 1","def g(): return 2"],normalize_embeddings=True)
        q=m.encode(["return value is incorrect"],prompt_name="query",normalize_embeddings=True)
        assert v.shape[0]==2 and v.shape[1]==q.shape[1] and np.isfinite(v).all() and np.isfinite(q).all()
        print("MODEL SMOKE PASS",v.shape,q.shape,flush=True)
    return torch.__version__

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check-only",action="store_true")
    p.add_argument("--model-smoke",action="store_true",help="Run actual SweRank model during check-only")
    p.add_argument("--device",choices=("cpu","cuda"),default="cuda")
    p.add_argument("--threshold-gib",type=float,default=10)
    p.add_argument("--reserve-gib",type=float,default=12)
    p.add_argument("--hard-free-gib",type=float,default=3)
    p.add_argument("--chunk-seconds",type=int,default=7200)
    p.add_argument("--retry-seconds",type=int,default=300)
    p.add_argument("--max-stalls",type=int,default=5)
    args=p.parse_args(argv)
    if not 0<args.threshold_gib<=10 or not 0<args.hard_free_gib<args.reserve_gib or args.reserve_gib<args.threshold_gib+2 or args.chunk_seconds<60 or args.max_stalls<1 or args.retry_seconds<0:
        p.error("Require safe disk limits, positive retry budget and threshold <=10 GiB")
    config,names,metadata=validate_batch()
    expected={r["repo"]:str(r["repo_id"]) for r in metadata}
    runtime=HERE/"runtime";runtime.mkdir(exist_ok=True)
    load_local_env()
    token=os.getenv("SWERANK_UPLOAD_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token or not os.getenv("GITHUB_TOKEN"):raise ValueError("Set GITHUB_TOKEN and optionally SWERANK_UPLOAD_TOKEN in root .env")
    if not remote_matches(git(ROOT,"remote","get-url","--push",config["remote"],capture=True),config["repository"]):raise ValueError("Unexpected push remote")
    os.environ.update(SWERANK_STREAMING="1",SWERANK_EMBED_DEVICE=args.device,
                      SWERANK_STREAM_LEDGER=str(runtime/"offload_ledger.json"),
                      SWERANK_STREAM_BYTES=str(int(args.threshold_gib*GIB)),
                      SWERANK_FREE_BYTES=str(int(args.reserve_gib*GIB)),SWERANK_SHARD_COUNT=str(config["shard_count"]),
                      GIT_TERMINAL_PROMPT="0",GCM_INTERACTIVE="never")
    os.environ.setdefault("SWERANK_API_INTERVAL","1.0")
    os.environ.setdefault("SWERANK_API_MAX_WAIT","300")
    os.environ.setdefault("OMP_NUM_THREADS","8")
    n=int(os.environ.get("GIT_CONFIG_COUNT","0"))
    os.environ.update({"GIT_CONFIG_COUNT":str(n+1),f"GIT_CONFIG_KEY_{n}":"core.longpaths",f"GIT_CONFIG_VALUE_{n}":"true"})
    with exclusive_run(runtime/"runner.lock"):
        # Do not coexist with old publisher artifacts; they may contain uncommitted exports.
        if (runtime/"publisher").exists() or (runtime/"exports").exists():
            raise ValueError("Old publisher/exports exist. Inspect them before streaming migration; nothing deleted.")
        version=preflight_cuda(args.device,config["model_revision"],args.model_smoke)
        protocol=make_protocol(config,runtime,args.device,version)
        remote=Remote(token)
        meta=remote.call("GET","")
        if meta.get("private") is not False:raise ValueError("Unexpected destination visibility")
        # A metadata GET is not proof of write access; create/verify a small durable probe on the manifest branch.
        remote.ensure_branch()
        remote.put_json("server_crawl_5000/streaming_preflight.json",{"schema":"school-stream-v1","purpose":"write-access probe"})
        from sample_sweloc import api
        budget=api("/rate_limit",os.environ["GITHUB_TOKEN"])
        print("CORE API REMAINING",budget["resources"]["core"]["remaining"],flush=True)
        protocol=adopt(runtime,protocol,args.check_only)
        if args.check_only:
            print("PREFLIGHT PASS; no crawl or local deletion",flush=True);return 0
        state_path=runtime/"stream_state.json"
        state=read(state_path) if state_path.exists() else {"run_id":"stream5000-"+time.strftime("%Y%m%dT%H%M%SZ",time.gmtime())}
        write(state_path,state)
        # Pending uploads are resolved before starting any writer.
        if (runtime/"offload_pending.json").exists() or any(r.get("cleanup_pending") for r in ledger(runtime)["repos"].values()):
            offload(runtime,expected,protocol,force=True)
        for shard in range(config["shard_count"]):
            if execute(collector_command(config,shard,runtime,True),runtime):raise RuntimeError("Shard config validation failed")
        for shard in range(config["shard_count"]):
            folder=runtime/"raw"/f"master-shard-{shard}"
            marker=folder/"offload_requested.json"
            stalls=0
            while not (folder/"shard_complete.json").exists():
                marker.unlink(missing_ok=True)
                if raw_size(runtime)>=args.threshold_gib*GIB or shutil.disk_usage(runtime).free<args.reserve_gib*GIB:
                    if not offload(runtime,expected,protocol):raise RuntimeError("Disk threshold reached but no valid completed repo can be offloaded")
                    status(runtime,expected,config)
                    continue
                before=progress_signature(folder)
                code=execute(collector_command(config,shard,runtime),runtime,args.chunk_seconds,int(args.hard_free_gib*GIB))
                if code==125 or marker.exists():
                    if not offload(runtime,expected,protocol):raise RuntimeError("Disk guard stopped crawl; no safe completed data to remove")
                    marker.unlink(missing_ok=True)
                    status(runtime,expected,config)
                    stalls=0;continue
                if (folder/"shard_complete.json").exists():break
                after=progress_signature(folder)
                # A heartbeat alone is not checkpoint advancement.
                stalls=stalls+1 if before==after else 0
                if stalls>=args.max_stalls:
                    print("SHARD NEEDS ATTENTION",shard,flush=True);break
                time.sleep(args.retry_seconds)
            # Flush every shard, even when smaller than threshold. Keeps crash recovery bounded.
            while offload(runtime,expected,protocol,force=True):status(runtime,expected,config)
        while offload(runtime,expected,protocol,force=True):status(runtime,expected,config)
        result=status(runtime,expected,config,final=True)
        # Final index contains only metadata; global selection/report must run after restoring all raw batches.
        index={"schema":"school-stream-v1","run_id":state["run_id"],"protocol":protocol,
               "status":result,"shards":[{"index":i,"config":read(runtime/"raw"/f"master-shard-{i}"/"config.json"),
                   "complete":(runtime/"raw"/f"master-shard-{i}"/"shard_complete.json").exists()} for i in range(config["shard_count"])]}
        maintenance=runtime/"streaming_maintenance.json"
        if maintenance.exists():index["maintenance"]=read(maintenance)
        # Immutable index for each finalization (including PARTIAL).
        name=state["run_id"]+"-"+time.strftime("%Y%m%dT%H%M%SZ",time.gmtime())
        remote.put_json("server_crawl_5000/indexes/"+name+".json",index)
        print("INDEX",name,"STATUS",result["status"],flush=True)
        return 0 if result["status"]=="OFFLOAD_COMPLETE" else 2

if __name__=="__main__":
    try:raise SystemExit(main())
    except KeyboardInterrupt:
        print("Stopped; checkpoints retained",file=sys.stderr);raise SystemExit(130)
    except Exception as exc:
        print("STREAMING STOPPED:",exc,file=sys.stderr);raise SystemExit(1)
