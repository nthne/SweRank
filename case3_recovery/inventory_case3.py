#!/usr/bin/env python3
"""Union the frozen branch manifest, local raw issues and historical reports.

Count issues once; retain every locator and flag conflicting evaluations. No LLM.
"""
import argparse
import collections
import csv
import json
import os
import re
from pathlib import Path
from datetime import datetime, timezone

from reverse_case3 import digest, dump, read

CASE = 'case3_no_topk_path'
SKIP = {'.git', '.venv', '.venv-crawl', '__pycache__', 'node_modules', 'snapshots',
        'embedding_cache', 'graph_cache', 'site-packages','base_sources','downloads'}


def discover(roots, output):
    seen = set()
    for root in roots:
        for base, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and (Path(base)/d).resolve() != output.resolve())
            for name in sorted(files):
                if name not in {'result.json', 'case3_graph_diagnostics.jsonl'}:
                    continue
                path = (Path(base)/name).resolve()
                if path not in seen:
                    seen.add(path)
                    yield path


def inventory(manifest, roots, output):
    with manifest.open(encoding='utf-8-sig', newline='') as stream:
        branch = list(csv.DictReader(stream))
    rows = {r['instance_id']: dict(r, origins=['branch_manifest'], raw_locations=[], report_locations=[])
            for r in branch}
    failures = []; raw_copies = 0; raw_ids = set(); evaluated = set(); classifications = collections.defaultdict(set)
    for path in discover(roots, output):
        try:
            records = [read(path)] if path.name == 'result.json' else [json.loads(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]
            for result in records:
                iid = result.get('instance_id')
                if path.name == 'result.json':
                    evaluated.add(iid); classifications[iid].add(result.get('case'))
                if result.get('case') != CASE:
                    continue
                if not isinstance(iid, str) or Path(iid).name != iid or iid in {'.', '..'}:
                    raise ValueError('Invalid instance ID')
                origin = 'local_raw' if path.name == 'result.json' else 'local_report'
                row = rows.setdefault(iid, {k:result.get(k, '') for k in ('instance_id','repo','repo_id','issue_number','issue_url','pr_url','base_commit','target','target_rank')})
                row.setdefault('origins', []); row.setdefault('raw_locations', []); row.setdefault('report_locations', [])
                if origin not in row['origins']: row['origins'].append(origin)
                if origin == 'local_report':
                    row['report_locations'].append(str(path))
                    # Primary report names encode the exact original Actions run.
                    primary=next((re.fullmatch(r'primary-(\d+)',part) for part in path.parts if re.fullmatch(r'primary-(\d+)',part)),None)
                    locator=Path(result.get('artifact_path',''))
                    if primary and len(locator.parts)>2 and locator.parts[0].startswith('master-shard-') and not row.get('run_id'):
                        row.update(run_id=primary.group(1),raw_artifact=locator.parts[0],artifact_path=Path(*locator.parts[1:]).parent.as_posix())
                    continue
                raw_copies += 1; raw_ids.add(iid)
                directory = path.parent
                loc = {'source_dir': str(directory), 'target_rank':result.get('target_rank'),
                       'base_commit':result.get('base_commit'), 'target':result.get('target')}
                loc['matches_canonical'] = all(str(result.get(k)) == str(row.get(k)) for k in ('base_commit','target','target_rank'))
                if row.get('run_id') and row.get('raw_artifact'):
                    suffix=Path(row['run_id'])/row['raw_artifact']/row['artifact_path']
                    loc['canonical_locator']=directory.parts[-len(suffix.parts):]==suffix.parts
                loc['complete'] = all((directory/f).is_file() for f in ('issue.json','graph.json','ranking.json','snapshot.json'))
                if loc['complete']:
                    issue, graph, ranking = (read(directory/f) for f in ('issue.json','graph.json','ranking.json'))
                    loc['evaluation_digest'] = digest([issue['base_commit'],issue['target'],issue['query'],graph,ranking])
                    snapshot = read(directory/'snapshot.json')
                    loc['snapshot_available'] = (directory.parent.parent/'snapshots'/snapshot['file']).is_file()
                row['raw_locations'].append(loc)
        except Exception as error:
            failures.append({'path':str(path),'error':type(error).__name__+': '+str(error)})
    for iid, row in rows.items():
        locations = row['raw_locations']
        eligible = [loc for loc in locations if loc['matches_canonical'] and loc['complete']]
        authoritative=[loc for loc in eligible if loc.get('canonical_locator')]
        if authoritative: eligible=authoritative
        versions = {loc['evaluation_digest'] for loc in eligible}
        row['raw_conflict'] = len(versions) > 1
        row['classification_conflict'] = len(classifications[iid]) > 1
        row['source_dir'] = ''
        if eligible and not row['raw_conflict'] and not row['classification_conflict']:
            best = sorted(eligible, key=lambda loc:(not loc.get('snapshot_available'), loc['source_dir']))[0]
            row['source_dir'] = best['source_dir']
        row['raw_status'] = ('conflicting_evaluations' if row['raw_conflict'] or row['classification_conflict'] else
                             'ready' if row['source_dir'] else 'missing_or_incompatible_raw')
    values = sorted(rows.values(), key=lambda r:(r['repo'],int(r.get('issue_number') or 0)))
    branch_ids = {r['instance_id'] for r in branch}
    summary = {'scanned_at_utc':datetime.now(timezone.utc).isoformat(),'branch_manifest_case3':len(branch),'local_raw_case3_copies':raw_copies,
               'local_raw_case3_unique':len(raw_ids),'overlap_branch_local_raw':len(raw_ids & branch_ids),
               'local_raw_extra':len(raw_ids-branch_ids),'union_case3':len(rows),
               'report_only_case3':sum(r['origins']==['local_report'] for r in values),
               'union_repositories':len({r['repo'] for r in values}),
               'local_evaluated_unique':len(evaluated),'raw_statuses':dict(collections.Counter(r['raw_status'] for r in values)),
               'classification_conflicts':sum(r['classification_conflict'] for r in values),
               'scan_errors':len(failures),'scope':'Frozen branch manifest plus local raw and case3 diagnostic reports; not a live crawler total'}
    dump(output/'inventory.json',values); dump(output/'inventory_summary.json',summary); dump(output/'scan_errors.json',failures)
    fields = list(branch[0]) + ['source_dir','origins','raw_status','raw_conflict','classification_conflict']
    with (output/'combined_manifest.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader()
        for row in values: writer.writerow(dict(row,origins='|'.join(row['origins'])))
    # Downloader uses this subset, so compatible local shards are never fetched again.
    missing = [r for r in values if r['raw_status'] != 'ready' and r.get('run_id') and r.get('raw_artifact')]
    with (output/'missing_artifacts.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(missing)
    print(json.dumps(summary,indent=2))
    return values, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,default=Path(__file__).with_name('case3_manifest_588.csv'))
    parser.add_argument('--input',type=Path,nargs='+',default=[Path('outputs'),Path('work'),Path('datasets')])
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args();inventory(args.manifest,args.input,args.output)


if __name__ == '__main__': main()
