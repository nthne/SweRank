"""Restore verified streaming batches on a spacious machine, never on the crawler server."""
import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path,PurePosixPath
from tempfile import TemporaryDirectory
from offload import Remote, BRANCH, GIB
from sync_results import digest, PartReader, save
from run import HERE, ROOT, load_local_env, validate_batch
from navigation_resume import read

def get_json(remote,path):
    value=remote.call("GET","/contents/"+path+"?ref="+BRANCH)
    return json.loads(base64.b64decode(value["content"]))

def safe_path(root,name):
    p=PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name or not name.startswith("raw/master-shard-"):
        raise ValueError("Unsafe archive member "+name)
    dest=root.joinpath(*p.parts)
    if not dest.resolve().is_relative_to(root.resolve()):raise ValueError("Unsafe destination")
    return dest

def download(remote,asset,target):
    if target.exists() and target.stat().st_size==asset["bytes"] and digest(target)==asset["sha256"]:return
    tmp=target.with_suffix(target.suffix+".tmp")
    with remote.session.get(remote.root+"/releases/assets/"+str(asset["asset_id"]),
        headers={"Accept":"application/octet-stream"},stream=True,timeout=(30,900)) as response:
        response.raise_for_status()
        with tmp.open("wb") as f:
            for block in response.iter_content(1024*1024):f.write(block)
    if tmp.stat().st_size!=asset["bytes"] or digest(tmp)!=asset["sha256"]:raise ValueError("Asset checksum mismatch")
    tmp.replace(target)

def restore_batch(root,folder,record):
    manifest=read(folder/"archive.json")
    if manifest!=record["archive_manifest"]:raise ValueError("Manifest mismatch")
    if digest(folder/"file_inventory.json")!=manifest["file_inventory_sha256"]:raise ValueError("Inventory checksum mismatch")
    inventory={x["path"]:x for x in read(folder/"file_inventory.json")}
    paths=[]
    for part in manifest["parts"]:
        if not re.fullmatch(r"dataset\.tar\.gz\.part\d{5}",part["name"]):raise ValueError("Invalid part name")
        p=folder/part["name"]
        if p.stat().st_size!=part["bytes"] or digest(p)!=part["sha256"]:raise ValueError("Part mismatch")
        paths.append(p)
    seen=set()
    with PartReader(paths) as raw,io.BufferedReader(raw) as stream:
        with tarfile.open(fileobj=stream,mode="r|gz") as tar:
            for member in tar:
                if not member.isfile() or member.name in seen or member.name not in inventory:raise ValueError("Archive inventory mismatch")
                target=safe_path(root,member.name);target.parent.mkdir(parents=True,exist_ok=True)
                item=inventory[member.name];h=hashlib.sha256()
                tmp=target.with_name(target.name+".restore-tmp")
                with tar.extractfile(member) as src,tmp.open("wb") as dst:
                    for block in iter(lambda:src.read(1024*1024),b""):h.update(block);dst.write(block)
                if member.size!=item["bytes"] or h.hexdigest()!=item["sha256"]:raise ValueError("Extracted checksum mismatch")
                if target.exists():
                    if digest(target)!=item["sha256"]:raise ValueError("Refusing conflicting restore: "+str(target))
                    tmp.unlink()
                else:tmp.replace(target)
                seen.add(member.name)
    if seen!=set(inventory):raise ValueError("Missing archive members")

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--index",required=True,help="Index basename without .json")
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--report",action="store_true")
    a=p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]+",a.index):p.error("Invalid index name")
    output=a.output.resolve()
    if output.is_relative_to((HERE/"runtime").resolve()):p.error("Restore to a separate spacious directory")
    load_local_env(); remote=Remote(os.getenv("SWERANK_UPLOAD_TOKEN") or os.getenv("GITHUB_TOKEN"))
    index=get_json(remote,"server_crawl_5000/indexes/"+a.index+".json")
    config,names,metadata=validate_batch()
    if index["protocol"]["input"]["config"]!=config:raise ValueError("Index input config mismatch")
    output.mkdir(parents=True,exist_ok=True)
    marker=output/"restore_index.json"
    if marker.exists() and read(marker)!=index:raise ValueError("Output is already bound to another index")
    save(marker,index)
    for shard in index["shards"]:
        folder=output/"raw"/f"master-shard-{shard['index']}"
        save(folder/"config.json",shard["config"])
        save(folder/"exclusions.json",read(HERE/"exclusions.json"))
        if shard["complete"]:save(folder/"shard_complete.json",{"status":"restored_from_index"})
    for batch in index["status"]["batches"]:
        tag=batch["batch_id"]
        if not re.fullmatch(r"crawl5000-[0-9TZ]+",tag):raise ValueError("Invalid batch tag")
        receipt=output/"receipts"/(tag+".json")
        record=get_json(remote,"server_crawl_5000/batches/"+tag+".json")
        if record["status"]!="READY" or record["batch_id"]!=tag or record["archive_manifest"]["protocol"]!=index["protocol"]:raise ValueError("Invalid batch manifest")
        if receipt.exists():
            if read(receipt)!=record:raise ValueError("Receipt mismatch")
            continue
        folder=output/"downloads"/tag;folder.mkdir(parents=True,exist_ok=True)
        for asset in record["assets"]:
            if not re.fullmatch(r"dataset\.tar\.gz\.part\d{5}|archive\.json|file_inventory\.json",asset["name"]):raise ValueError("Invalid asset")
            download(remote,asset,folder/asset["name"])
        restore_batch(output,folder,record)
        save(receipt,record);shutil.rmtree(folder)
        print("RESTORED",tag,flush=True)
    if a.report:
        from run import finalize
        result=finalize(output,config,names,metadata)
        print(json.dumps(result,indent=2))
        return 0 if result["status"]=="COMPLETE" else 2
    return 0

if __name__=="__main__":raise SystemExit(main())
