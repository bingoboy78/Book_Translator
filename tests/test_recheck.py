import json
from pathlib import Path
import unittest
from unittest.mock import patch
import test_workflow as fixtures
from test_workflow import FakeUnitModel
from booktranslate.workflow import workflow
from booktranslate.store import Store
from booktranslate.model import sha256


class RecheckTests(unittest.TestCase):
    setUp=fixtures.UnitTests.setUp
    source=fixtures.WorkflowTests.source

    def test_recheck_only_flagged_units_in_new_job_without_changing_parent(self):
        from booktranslate.recheck import recheck_book
        parent=workflow(self.source(),self.root/'jobs',self.root/'out',client=FakeUnitModel())
        with Store.open(parent['job']) as s:
            selected={r['id'] for r in s.db.execute("select id from workflow_units where flags!='[]' or issues!='[]'")}
            before=[dict(r) for r in s.db.execute('select * from blocks order by seq')]
            beforeworkflow=s.meta('workflow')
        self.assertTrue(selected)
        original_hash=sha256(parent['output']);reviewed=[]
        class Editor(FakeUnitModel):
            def translate(self,*args):raise AssertionError('No new initial translation allowed')
            def review(self,unit,*args):reviewed.append(unit['id']);return super().review(unit,*args)
        messages=[]
        result=recheck_book(parent['job'],client=Editor(),progress=lambda *args:messages.append(args))
        self.assertNotEqual(result['job'],parent['job'])
        self.assertNotEqual(result['output'],parent['output'])
        self.assertEqual(set(reviewed),selected)
        self.assertTrue(all(m[2]==len(selected) for m in messages if m[0]=='review'))
        self.assertEqual(sha256(parent['output']),original_hash)
        with Store.open(parent['job']) as s:
            self.assertEqual(before,[dict(r) for r in s.db.execute('select * from blocks order by seq')])
            self.assertEqual(s.meta('workflow'),beforeworkflow)
        with Store.open(result['job']) as s:
            self.assertEqual(s.meta('recheck_origin')['job'],parent['job'])
            self.assertEqual(s.meta('recheck_origin')['selected_units'],sorted(selected))
        again=Editor();second=recheck_book(parent['output'],client=again)
        self.assertEqual(second['job'],result['job']);self.assertEqual(again.reviews,0)

    def test_preparation_does_not_call_model_and_repeat_resumes_same_child(self):
        from booktranslate.recheck import recheck_book
        parent=workflow(self.source(),self.root/'jobs',self.root/'out',client=FakeUnitModel())
        prepared=recheck_book(parent['job'],prepare_only=True)
        again=recheck_book(parent['job'],prepare_only=True)
        self.assertEqual(prepared['job'],again['job'])
        self.assertEqual(prepared['state'],'prepared')
        self.assertIsNone(prepared['output'])
        self.assertGreater(prepared['review_units'],0)
        class Interrupted(FakeUnitModel):
            def review(self,*args):raise RuntimeError('recheck interrupted')
        with self.assertRaisesRegex(RuntimeError,'recheck interrupted'):
            recheck_book(parent['job'],client=Interrupted())
        result=recheck_book(prepared['job'],client=FakeUnitModel())
        self.assertEqual(result['job'],prepared['job']);self.assertTrue(Path(result['output']).exists())

    def test_incomplete_or_unknown_job_cannot_start_completed_book_recheck(self):
        from booktranslate.recheck import recheck_book
        parent=workflow(self.source(),self.root/'jobs',self.root/'out',client=FakeUnitModel(),max_units=1)
        with self.assertRaisesRegex(ValueError,'заверш|готов'):
            recheck_book(parent['job'])
        with self.assertRaises(FileNotFoundError):recheck_book(self.root/'absent.epub')

    def test_cli_recheck_uses_selected_job_without_prompt(self):
        from booktranslate.cli import main
        import contextlib,io
        result={'job':'fixture','state':'prepared','output':None}
        with patch('booktranslate.recheck.recheck_book',return_value=result) as run,patch('builtins.input',side_effect=AssertionError('prompt')),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['workflow-recheck','fixture','--prepare-only']),0)
        self.assertTrue(run.call_args.kwargs['prepare_only'])


if __name__=='__main__':unittest.main()
