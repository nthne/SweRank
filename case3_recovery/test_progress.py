import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from reverse_case3 import REVIEW_POLICY,dump
from consolidate_progress import export


class ProgressTests(unittest.TestCase):
    def test_legacy_selection_is_held_and_rejected_overlay_keeps_manual_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);legacy=root/'legacy';current=root/'current';output=root/'exports'
            dump(root/'exclusions.json',{'excluded_repos':['excluded/repo']})
            selected={'nodes':['A','T'],'hops':1,'score':95,'production_path':True,
                      'function_links':['https://example/A','https://example/T'],
                      'reason':'old decision','edge_evidence':['A calls T']}
            row={'instance_id':'one','repo':'included/repo','issue_number':1,
                 'status':'accepted_auxiliary','selected':selected}
            dump(legacy/'issues/one.json',row)
            config={'output':str(output),'layers':[str(legacy),str(current)],'exclusions':str(root/'exclusions.json')}
            with patch('consolidate_progress.verify_selected',return_value=2):summary=export(config)
            self.assertEqual(summary['selected_current'],1)
            self.assertEqual(summary['training_ready_production'],0)
            csv_path=output/'case3_llm_selected_manual_check.csv'
            with csv_path.open(encoding='utf-8-sig',newline='') as stream:
                reader=csv.DictReader(stream);fields=reader.fieldnames;rows=list(reader)
            rows[0]['manual_notes']='Keep this note';rows[0]['manual_verdict']='checked'
            with csv_path.open('w',encoding='utf-8-sig',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(rows)
            dump(current/'issues/one.json',dict(row,status='no_accepted_path',selected=None,
                 review_policy=REVIEW_POLICY,quality_reason='insufficient_issue_description'))
            summary=export(config)
            self.assertEqual(summary['known_unique_case3'],1)
            self.assertEqual(summary['selected_current'],0)
            with csv_path.open(encoding='utf-8-sig',newline='') as stream:rows=list(csv.DictReader(stream))
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['manual_notes'],'Keep this note')
            self.assertEqual(rows[0]['quality_status'],'rejected')
            self.assertEqual(rows[0]['node_1_link'],'https://example/T')

    def test_training_export_excludes_benchmark_and_teacher_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);reviews=root/'reviews'
            dump(root/'exclusions.json',{'excluded_repos':['excluded/repo']})
            for iid,repo,production in [('one','included/repo',True),('two','excluded/repo',True),('three','teacher/repo',False)]:
                selected={'nodes':['A','T'],'hops':1,'score':90,'production_path':production,
                          'function_links':['https://example/A','https://example/T'],
                          'reason':'evidence','edge_evidence':['edge']}
                dump(reviews/'issues'/f'{iid}.json',{'instance_id':iid,'repo':repo,'issue_number':1,
                     'status':'accepted_auxiliary' if production else 'accepted_teacher_test_or_unranked',
                     'selected':selected,'review_policy':REVIEW_POLICY})
            config={'output':str(root/'exports'),'layers':[str(reviews)],'exclusions':str(root/'exclusions.json')}
            with patch('consolidate_progress.verify_selected',return_value=2):summary=export(config)
            self.assertEqual(summary['issue_relevance_passed'],3)
            self.assertEqual(summary['training_ready_production'],1)
            self.assertEqual(summary['selected_benchmark_overlap'],1)


if __name__=='__main__':unittest.main()
