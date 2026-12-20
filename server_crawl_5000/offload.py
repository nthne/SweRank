"""Immutable GitHub Release batches; verify remote bytes before deleting completed repo folders."""
import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import time
from pathlib import Path
import requests
from sync_results import PartWriter, PartReader, digest, save, OMITTED

MIB=1024**2
GIB=1024**3
REPO="nthne/SweRank"
BRANCH="crawl/server-5000-manifests"

class Remote:
    def __init__(self, token):
        if not token:raise ValueError("Set SWERANK_UPLOAD_TOKEN (GitHub Contents write permission)")
        self.session=requests.Session()
        self.session.headers.update(Authorization="Bearer "+token,Accept="application/vnd.github+json",
                                    **{"X-GitHub-Api-Version":"2022-11-28"})
        self.root="https://api.github.com/repos/"+REPO
    def call(self, method, path, **kw):
        url=path if path.startswith("https://") else self.root+path
        if not url.startswith(("https://api.github.com/","https://uploads.github.com/")):
            raise ValueError("Unexpected GitHub API host")
        r=self.session.request(method,url,timeout=(30,900),**kw)
        if r.status_code>=400:
            raise RuntimeError(f"GitHub {method} {r.status_code}: {r.text[:300]}")
        return r.json()
    def lookup(self, path):
        r=self.session.get(self.root+path,timeout=60)
        if r.status_code==404:return None
        r.raise_for_status()
        return r.json()
    def ensure_branch(self):
        if self.lookup("/git/ref/heads/"+BRANCH) is None:
            sha=self.call("GET","/git/ref/heads/main")["object"]["sha"]
            self.call("POST","/git/refs",json={"ref":"refs/heads/"+BRANCH,"sha":sha})
    def put_json(self, key, value):
        content=json.dumps(value,sort_keys=True,ensure_ascii=False,indent=2).encode("utf8")
        old=self.lookup("/contents/"+key+"?ref="+BRANCH)
        if old is None:
            self.call("PUT","/contents/"+key,json={"message":"Store streaming crawl metadata", "content":base64.b64encode(content).decode(),"branch":BRANCH})
        remote=self.call("GET","/contents/"+key+"?ref="+BRANCH)
        if base64.b64decode(remote["content"])!=content:raise ValueError("Remote metadata mismatch")
    def verify_asset(self, asset, local):
        if asset["state"]!="uploaded" or asset["size"]!=local.stat().st_size:
            raise ValueError("Asset not fully uploaded: "+local.name)
        expected="sha256:"+digest(local)
        if asset.get("digest"):
            if asset["digest"]!=expected:raise ValueError("Remote SHA256 mismatch: "+local.name)
        else:
            # Older API responses may omit digest. Hash the remote bytes without storing a copy.
            with self.session.get(self.root+"/releases/assets/"+str(asset["id"]),
                                  headers={"Accept":"application/octet-stream"},stream=True,timeout=(30,900)) as r:
                r.raise_for_status()
                h=hashlib.sha256()
                for block in r.iter_content(MIB):h.update(block)
            if "sha256:"+h.hexdigest()!=expected:raise ValueError("Downloaded asset SHA256 mismatch")
    def publish(self, folder, manifest):
        """Retry transient transport failures by re-discovering durable remote state.

        A failed POST may have committed the asset or manifest before the response
        was lost. Never blindly retry a request body; resume the verified batch.
        """
        for attempt in range(5):
            try:
                return self._publish_once(folder,manifest)
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
                    requests.exceptions.ChunkedEncodingError) as exc:
                if attempt==4:raise
                delay=min(15*(2**attempt),120)
                print("UPLOAD NETWORK RETRY",manifest["batch_id"],
                      f"{attempt+1}/4",type(exc).__name__,f"waiting {delay}s",flush=True)
                time.sleep(delay)

    def _publish_once(self, folder, manifest):
        tag=manifest["batch_id"]
        release=self.lookup("/releases/tags/"+tag)
        if release is None:
            release=self.call("POST","/releases",json={"tag_name":tag,"target_commitish":"main","name":tag,
                  "body":"Immutable SweRank crawl batch; see archive.json and Git manifest branch.",
                  "draft":False,"prerelease":True})
        rid=release["id"]
        def assets():
            all_assets=[]
            for page in range(1,100):
                rows=self.call("GET",f"/releases/{rid}/assets?per_page=100&page={page}")
                all_assets.extend(rows)
                if len(rows)<100:return {a["name"]:a for a in all_assets}
            raise RuntimeError("Asset pagination exceeded")
        existing=assets()
        paths=[folder/x["name"] for x in manifest["parts"]]+[folder/"file_inventory.json",folder/"archive.json"]
        verified=[]
        for path in paths:
            a=existing.get(path.name)
            if a and a["state"]=="starter":
                # An interrupted upload can report the intended size, not zero.
                # Never mutate a published batch or an asset marked uploaded.
                key="server_crawl_5000/batches/"+tag+".json"
                if self.lookup("/contents/"+key+"?ref="+BRANCH) is not None:
                    raise ValueError("Incomplete asset in published batch; refusing replacement: "+path.name)
                print("RETRY INCOMPLETE UPLOAD",tag,path.name,a["size"],flush=True)
                r=self.session.delete(self.root+"/releases/assets/"+str(a["id"]),timeout=60)
                r.raise_for_status();a=None
            if a is None:
                print("UPLOAD",tag,path.name,path.stat().st_size,flush=True)
                with path.open("rb") as f:
                    a=self.call("POST",release["upload_url"].split("{")[0],params={"name":path.name},
                                headers={"Content-Type":"application/octet-stream"},data=f)
            self.verify_asset(a,path)
            verified.append({"name":path.name,"asset_id":a["id"],"sha256":digest(path),"bytes":path.stat().st_size})
        # Re-query server before acknowledging publication; branch holds only metadata.
        final=assets()
        for path in paths:
            self.verify_asset(final[path.name],path)
        self.ensure_branch()
        record={"status":"READY","batch_id":tag,"release_id":rid,"release_url":release["html_url"],
                "assets":verified,"archive_manifest":manifest}
        key="server_crawl_5000/batches/"+tag+".json"
        content=json.dumps(record,sort_keys=True,ensure_ascii=False,indent=2).encode("utf8")
        old=self.lookup("/contents/"+key+"?ref="+BRANCH)
        if old is None:
            self.call("PUT","/contents/"+key,json={"message":"Record verified crawl batch "+tag,
                "content":base64.b64encode(content).decode(),"branch":BRANCH})
        remote=self.call("GET","/contents/"+key+"?ref="+BRANCH)
        if base64.b64decode(remote["content"])!=content:raise ValueError("Remote Git manifest mismatch")
        return record

def raw_size(runtime):
    return sum(p.stat().st_size for p in (Path(runtime)/"raw").rglob("*") if p.is_file())

def completed(runtime, ledger, expected):
    """Only fully evaluated repositories, with matching frozen identity, can be offloaded."""
    from navigation_resume import read, selected_rows, validate_result
    from navigation_quarantine import validate_quarantine
    out=[]
    for folder in sorted((runtime/"raw").glob("master-shard-*/repos/*")):
        if not folder.is_dir() or not (folder/"complete.json").is_file():continue
        if any((folder/n).exists() for n in ("repo_error.json","api_deferred.json")):continue
        try:
            meta=read(folder/"repository.json");name=meta["full_name"].lower()
            info=read(folder/"complete.json")
            if name in ledger["repos"] or str(meta["id"])!=expected.get(name):continue
            if folder.name!=name.replace("/","__") or info.get("issue_errors")!=0:continue
            rows=list(selected_rows(read(folder/"collection.json")["rows"]))
            stats={"issues":len(rows),"evaluated":0,"quarantined":0,"canonical":0,"multihop":0,"cases":{}}
            valid=True
            for row in rows:
                d=folder/"issues"/row["instance_id"]
                if validate_result(d)[0]:
                    r=read(d/"result.json");stats["evaluated"]+=1
                    stats["canonical"]+=int(bool(r.get("canonical")))
                    stats["multihop"]+=int(bool(r.get("multihop_eligible")))
                    case=r["case"];stats["cases"][case]=stats["cases"].get(case,0)+1
                elif validate_quarantine(d)[0]:stats["quarantined"]+=1
                else:valid=False;break
            if valid:out.append({"name":name,"id":str(meta["id"]),"path":folder.relative_to(runtime).as_posix(),"stats":stats})
        except (OSError,ValueError,KeyError,TypeError):continue
    return out

def files_for(runtime, rows):
    for row in rows:
        root=runtime/row["path"]
        for current,dirs,files in os.walk(root):
            dirs[:]=sorted(d for d in dirs if d not in OMITTED)
            for name in sorted(files):
                p=Path(current)/name
                if p.is_symlink() or name.endswith((".tmp",".sqlite3",".sqlite3-wal",".sqlite3-shm")):continue
                if name==".env" or name.startswith(".env."):raise ValueError("Environment file in archive")
                yield p

def prepare(runtime, folder, rows, protocol):
    files=list(files_for(runtime,rows))
    source_bytes=sum(p.stat().st_size for p in files)
    # Incompressible data may require approximately its original size as staging.
    if shutil.disk_usage(runtime).free < source_bytes+2*GIB:
        raise RuntimeError("Insufficient staging space for this batch")
    folder.mkdir(parents=True,exist_ok=False)
    writer=PartWriter(folder,128*MIB)
    inventory=[]
    try:
        with gzip.GzipFile(fileobj=writer,mode="wb",mtime=0,compresslevel=3) as gz:
            with tarfile.open(fileobj=gz,mode="w|") as tar:
                for p in files:
                    name=p.relative_to(runtime).as_posix()
                    inventory.append({"path":name,"bytes":p.stat().st_size,"sha256":digest(p)})
                    tar.add(p,arcname=name,recursive=False)
    finally:writer.close()
    # Verify the actual archive contents against every original file, not just compressed bytes.
    parts=[{"name":n,"bytes":(folder/n).stat().st_size,"sha256":digest(folder/n)} for n in writer.parts]
    by_path={x["path"]:x for x in inventory}
    seen=set()
    with PartReader([folder/x["name"] for x in parts]) as raw,io.BufferedReader(raw) as stream:
        with tarfile.open(fileobj=stream,mode="r|gz") as tar:
            for member in tar:
                if member.name in seen or not member.isfile() or member.name not in by_path:raise ValueError("Archive inventory mismatch")
                with tar.extractfile(member) as f:
                    h=hashlib.sha256()
                    for block in iter(lambda:f.read(MIB),b""):h.update(block)
                row=by_path[member.name]
                if member.size!=row["bytes"] or h.hexdigest()!=row["sha256"]:raise ValueError("Archive content mismatch")
                seen.add(member.name)
    if seen!=set(by_path):raise ValueError("Missing archive files")
    # Per-file manifest stays in the Release, not the lightweight Git branch.
    save(folder/"file_inventory.json",inventory)
    # Include per-file inventory as an asset too; restore utility ignores this non-tar asset.
    manifest={"batch_id":folder.name,"format":"concatenated gzip-compressed tar volumes",
              "parts":parts,"source_files":len(files),"source_bytes":source_bytes,
              "repositories":rows,"protocol":protocol,"file_inventory_sha256":digest(folder/"file_inventory.json")}
    save(folder/"archive.json",manifest)
    return manifest

def cleanup(runtime, ledger):
    # Ledger is atomically committed only AFTER remote archive + manifest verification.
    for name,row in ledger["repos"].items():
        if not row.get("cleanup_pending"):continue
        folder=runtime/row["path"]
        expected=(runtime/"raw"/row["path"].split("/")[1]/"repos"/name.replace("/","__")).resolve()
        if folder.resolve()!=expected or not expected.is_relative_to((runtime/"raw").resolve()):
            raise ValueError("Unsafe cleanup path")
        if folder.exists():
            meta=json.loads((folder/"repository.json").read_text(encoding="utf8")) if (folder/"repository.json").exists() else None
            # A partially deleted tree after power loss may no longer have its metadata.
            if meta and str(meta["id"])!=row["id"]:raise ValueError("Cleanup identity mismatch")
            shutil.rmtree(folder)
        row["cleanup_pending"]=False
        save(runtime/"offload_ledger.json",ledger)

def offload(runtime, expected, protocol, force=False):
    runtime=Path(runtime); ledger_path=runtime/"offload_ledger.json"
    ledger=json.loads(ledger_path.read_text(encoding="utf8")) if ledger_path.exists() else {"repos":{},"batches":[]}
    pending=runtime/"offload_pending.json"
    if not pending.exists():
        if any(r.get("cleanup_pending") for r in ledger["repos"].values()):
            raise ValueError("Cleanup receipt has no pending job; refusing unverified deletion")
    if pending.exists():
        job=json.loads(pending.read_text(encoding="utf8"));folder=runtime/"offloads"/job["batch_id"]
        if not (folder/"archive.json").exists():
            # Interrupted preparation: originals are still intact.
            if folder.exists():shutil.rmtree(folder)
            manifest=prepare(runtime,folder,job["rows"],protocol)
        else:manifest=json.loads((folder/"archive.json").read_text(encoding="utf8"))
    else:
        rows=completed(runtime,ledger,expected)
        if not rows:return 0
        # Keep staging bounded even if total raw exceeds threshold.
        chosen=[];n=0
        budget=min(10*GIB,max(0,shutil.disk_usage(runtime).free-3*GIB))
        for row in rows:
            if len(chosen)>=100:break
            size=sum(p.stat().st_size for p in files_for(runtime,[row]))
            if n+size>budget:continue
            chosen.append(row);n+=size
        if not chosen:raise RuntimeError("No completed repository fits safe staging budget; originals retained")
        from datetime import datetime,timezone
        tag="crawl5000-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        job={"batch_id":tag,"rows":chosen};save(pending,job)
        folder=runtime/"offloads"/tag
        manifest=prepare(runtime,folder,chosen,protocol)
    if manifest["batch_id"]!=job["batch_id"] or manifest["repositories"]!=job["rows"] or manifest["protocol"]!=protocol:raise ValueError("Pending archive identity mismatch")
    for part in manifest["parts"]:
        p=folder/part["name"]
        if p.stat().st_size!=part["bytes"] or digest(p)!=part["sha256"]:raise ValueError("Staged archive corrupted")
    if digest(folder/"file_inventory.json")!=manifest["file_inventory_sha256"]:raise ValueError("Staged inventory corrupted")
    remote=Remote(os.getenv("SWERANK_UPLOAD_TOKEN") or os.getenv("GITHUB_TOKEN"))
    record=remote.publish(folder,manifest)
    # Persist receipt before any removal. Replaying a pending batch is idempotent.
    if not any(x["batch_id"]==manifest["batch_id"] for x in ledger["batches"]):
        ledger["batches"].append({"batch_id":manifest["batch_id"],"url":record["release_url"],"source_bytes":manifest["source_bytes"]})
    for row in manifest["repositories"]:
        if row["name"] not in ledger["repos"]:
            ledger["repos"][row["name"]]={**row,"batch_id":manifest["batch_id"],"cleanup_pending":True}
    save(ledger_path,ledger)
    cleanup(runtime,ledger)
    pending.unlink()
    shutil.rmtree(folder)
    print("OFFLOAD READY",manifest["batch_id"],"repos",len(manifest["repositories"]),"archived_total",len(ledger["repos"]),flush=True)
    return len(manifest["repositories"])
