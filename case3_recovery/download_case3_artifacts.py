#!/usr/bin/env python3
"""Download exact raw shards named by the frozen manifest using authenticated gh CLI."""
import argparse,csv,json,subprocess,pathlib
p=argparse.ArgumentParser();p.add_argument('--manifest',default='case3_manifest_588.csv');p.add_argument('--output',default='case3_raw');a=p.parse_args();out=pathlib.Path(a.output);out.mkdir(parents=True,exist_ok=True)
with open(a.manifest,encoding='utf-8-sig',newline='') as f: rows=list(csv.DictReader(f))
groups=sorted(set((r['run_id'],r['raw_artifact']) for r in rows)); log=[]
for run,name in groups:
    d=out/run/name;d.mkdir(parents=True,exist_ok=True);marker=d/'.download_complete'
    if marker.exists():log.append({'run':run,'artifact':name,'status':'already_downloaded'});continue
    # Use a fresh staging directory if a previous download failed; no overwrite of other artifacts.
    stage=d.parent/(name+'.staging');stage.mkdir(exist_ok=True)
    if any(stage.iterdir()):
        log.append({'run':run,'artifact':name,'status':'staging_not_empty_manual_cleanup_required'});continue
    r=subprocess.run(['gh','run','download',run,'--repo','nthne/SweRank','--name',name,'--dir',str(stage)],check=False)
    if r.returncode==0 and not any(d.iterdir()):
        d.rmdir();stage.rename(d);marker.touch();status='downloaded'
    else:status='failed_or_existing_output'
    log.append({'run':run,'artifact':name,'status':status});(out/'download_log.json').write_text(json.dumps(log,indent=2),encoding='utf-8')
(out/'download_log.json').write_text(json.dumps(log,indent=2),encoding='utf-8')
if any(x['status'] not in ('downloaded','already_downloaded') for x in log):raise SystemExit('Some raw artifacts unavailable; see download_log.json. Existing data preserved.')
