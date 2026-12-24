import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/collect'))
from navigation_fixtures import shard,issue,partial
from navigation_resume import read,write
from build_repository_inventory import scan,build_inventory
from master_navigation_report import summarize
from navigation_progress import snapshot


class IneligibleTests(unittest.TestCase):
    def test_bound_source_exclusion_is_counted_without_becoming_training_or_pending(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);raw=shard(base/'raw',0,1);row,directory=issue(raw);partial(raw,[row])
            (directory/'result.json').unlink();write(directory/'graph.json',{'nodes':[],'edges':[]})
            write(directory/'error.json',{'instance_id':row['instance_id'],'error':'empty_corpus'})
            write(directory.parent.parent/'collection.json',{**read(directory.parent.parent/'collection_progress.json'),'report':{'status':'eligible','issues':1}})
            write(raw/'shard_complete.json',{})
            snap=read(directory/'snapshot.json')
            receipt={key:row[key] for key in ('instance_id','repo','issue_number','base_commit')}
            receipt.update(reason='source_materialization_unavailable',snapshot_sha256=snap['sha256'],training_eligible=False)
            write(directory/'ineligible.json',receipt)
            with patch('navigation_source_io.WINDOWS',True):
                data=scan(raw)
                self.assertFalse(data['records'][0]['valid']);self.assertEqual(len(data['failures']),0)
                inventory=build_inventory(raw,base/'inventory')
                self.assertEqual((inventory['raw_unique'],inventory['evaluated_unique'],inventory['pending_unique'],inventory['ineligible_unique']),(1,0,0,1))
                report=summarize(raw,base/'report',1)
                self.assertEqual((report['status'],report['backlog_pending'],report['ineligible_unique']),('COMPLETE',0,1))
                progress=snapshot(raw)
                self.assertEqual((progress['pending_unique'],progress['errors'],progress['ineligible_unique']),(0,0,1))
                # A stale/manual receipt cannot suppress a changed snapshot.
                receipt['snapshot_sha256']='0'*64;write(directory/'ineligible.json',receipt)
                self.assertEqual(len(scan(raw)['failures']),1)


if __name__=='__main__':unittest.main()
