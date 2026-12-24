"""Review new Release Case 3 paths, preserving quota pauses and updating aggregate CSVs."""
import argparse
from datetime import datetime,timezone
from pathlib import Path
import subprocess
import sys

from navigation_resume import read,write

ROOT=Path(__file__).resolve().parents[2]


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--root',type=Path,required=True)
    args=parser.parse_args();root=args.root.resolve();output=root/'new-server-case3';output.mkdir(exist_ok=True)
    state={'status':'RUNNING','started_at_utc':datetime.now(timezone.utc).isoformat()}
    def save(stage,**fields):
        state.update(stage=stage,updated_at_utc=datetime.now(timezone.utc).isoformat(),**fields);write(output/'pipeline_status.json',state)
    def run(stage,command):
        save(stage)
        with (output/(stage+'.log')).open('a',encoding='utf8') as stream:
            child=subprocess.Popen(command,stdout=stream,stderr=subprocess.STDOUT);save(stage,pid=child.pid);code=child.wait()
        save(stage,pid=None,exit_code=code)
        return code
    manifest=root/'new_server_case3_llm_queue.csv';raw=root/'server-restored/raw';script=ROOT/'case3_recovery'
    try:
        code=run('prepare',[sys.executable,str(script/'reverse_case3.py'),'--manifest',str(manifest),'--input',str(raw),'--output',str(output/'prepared'),'--prepare-only','--min-hops','1'])
        if code:raise RuntimeError('Case 3 preparation failed')
        config=read(root/'progress_config.json')
        for name in ['prepared','review']:
            layer=str(output/name)
            if layer not in config['layers']:config['layers'].append(layer)
        write(root/'progress_config.json',config)
        code=run('review',[sys.executable,str(script/'reverse_case3.py'),'--manifest',str(manifest),'--input',str(raw),
             '--output',str(output/'review'),'--min-hops','1','--workers','1','--batch','4','--max-chars','500000'])
        if code:
            save('review',status='PAUSED',note='Operational/quota interruption; caches and checkpoints retained. No automatic retry loop.')
            return code
        code=run('finish',[sys.executable,str(script/'finish_review.py'),'--manifest',str(manifest),'--input',str(raw),
             '--output',str(output/'review'),'--min-hops','1','--workers','1'])
        if code:raise RuntimeError('Case 3 final verification needs attention')
        code=run('aggregate',[sys.executable,str(ROOT/'src/collect/aggregate_synced_crawls.py'),'--root',str(root)])
        if code:raise RuntimeError('Combined CSV export needs attention')
        save('finished',status='COMPLETE',totals=read(root/'crawl_totals.json'))
        return 0
    except Exception as error:
        save(state.get('stage','unknown'),status='NEEDS_ATTENTION',error=type(error).__name__+': '+str(error));raise


if __name__=='__main__':raise SystemExit(main())
