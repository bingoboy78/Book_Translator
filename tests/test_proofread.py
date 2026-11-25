import json
from pathlib import Path
import unittest
from unittest.mock import patch
from booktranslate.quality import assess
from booktranslate.store import Store
from booktranslate.model import sha256
from test_workflow import FakeUnitModel
import test_workflow as fixtures


class ProofQualityTests(unittest.TestCase):
    def test_numbers_and_references_cannot_move_between_inline_slots(self):
        from booktranslate.proofread import check_final_candidate
        unit={'parts':[{'id':'a','source':'Alpha revenue is 25%. [1]'},{'id':'b','source':'Beta revenue is 50%. [2]'}]}
        texts={'a':'Выручка Альфы составляет 50%. [2]','b':'Выручка Беты составляет 25%. [1]'}
        with self.assertRaisesRegex(ValueError,'slot|слот'):check_final_candidate(unit,texts,[],[])

    def test_inflections_match_but_unrelated_term_does_not(self):
        terms=[{'source':'product management','target':'управление продуктом','variants':[]}]
        for text in ('Практика управления продуктами.','Об управлении продуктом.'):
            self.assertNotIn('glossary:product management',assess('Product management practice.',text,terms))
        self.assertIn('glossary:product management',assess('Product management practice.','Управление персоналом.',terms))

    def test_russian_service_response_detected_without_rejecting_source_quote(self):
        self.assertIn('editor_comment',assess('The product goes to engineering.','Продукт передают разработчикам. Пожалуйста, предоставьте текст, который необходимо перевести.'))
        self.assertNotIn('editor_comment',assess('Please provide the text to translate.','Пожалуйста, предоставьте текст, который необходимо перевести.'))


class ProofreadTests(unittest.TestCase):
    setUp=fixtures.UnitTests.setUp
    source=fixtures.WorkflowTests.source

    def parent(self):
        from booktranslate.workflow import workflow
        return workflow(self.source(),self.root/'jobs',self.root/'out',client=FakeUnitModel())

    def test_child_reviews_all_units_and_preserves_parent_and_resume(self):
        from booktranslate.proofread import proofread_book
        parent=self.parent();digest=sha256(parent['output'])
        with Store.open(parent['job']) as s:original=s.rows();n=s.db.execute('select count(*) from workflow_units').fetchone()[0]
        class Editor(FakeUnitModel):
            def __init__(self):super().__init__();self.proofs=0
            def proofread(self,unit,texts,profile,terms):self.proofs+=1;return texts,[]
            def translate(self,*a):raise AssertionError('No initial translation')
            def review(self,*a):raise AssertionError('No old review')
            def repair(self,*a,**k):raise AssertionError('No native fragment repair')
        client=Editor();result=proofread_book(parent['job'],client=client)
        self.assertNotEqual(result['job'],parent['job']);self.assertGreaterEqual(client.proofs,n);self.assertLessEqual(client.proofs,2*n)
        calls=client.proofs
        self.assertEqual(sha256(parent['output']),digest)
        with Store.open(parent['job']) as s:self.assertEqual(original,s.rows())
        again=proofread_book(parent['job'],client=client)
        self.assertEqual(result['job'],again['job']);self.assertEqual(client.proofs,calls)
        self.assertTrue((Path(result['job'])/'proofread-report.html').is_file())

    def test_failure_is_bounded_preserves_text_and_marks_warning(self):
        from booktranslate.proofread import proofread_book
        parent=self.parent()
        class Bad(FakeUnitModel):
            def __init__(self):super().__init__();self.proofs=0
            def proofread(self,unit,texts,*a):self.proofs+=1;return {k:'' for k in texts},[]
        client=Bad();result=proofread_book(parent['job'],client=client)
        with Store.open(result['job']) as s,Store.open(parent['job']) as p:
            self.assertEqual([r['translation'] for r in s.rows()],[r['translation'] for r in p.rows()])
            self.assertTrue(s.db.execute("select 1 from final_checks where state='warning'").fetchone())
            self.assertTrue(all(r[0]<=2 for r in s.db.execute('select attempts from final_checks')))
        self.assertEqual(result['state'],'requires_review')

    def test_numbers_and_service_insertion_are_rejected(self):
        from booktranslate.proofread import proofread_book
        parent=self.parent()
        class Bad(FakeUnitModel):
            def proofread(self,unit,texts,*a):
                return {k:t.replace('25%','26%')+' Пожалуйста, предоставьте текст для перевода.' for k,t in texts.items()},[]
        result=proofread_book(parent['job'],client=Bad())
        with Store.open(result['job']) as s,Store.open(parent['job']) as p:
            self.assertEqual([r['translation'] for r in s.rows()],[r['translation'] for r in p.rows()])

    def test_changed_translation_invalidates_checkpoint(self):
        from booktranslate.proofread import proofread_book
        from booktranslate.workflow import resume_workflow
        parent=self.parent();child=proofread_book(parent['job'],client=FakeUnitModel(),max_units=1)
        self.assertEqual(child['state'],'paused')
        with Store.open(child['job']) as s:
            first=s.rows()[0]
            with s.db:s.db.execute('update blocks set translation=? where id=?',('Внешнее изменение',first['id']))
        with self.assertRaisesRegex(ValueError,'изменён|changed'):
            resume_workflow(child['job'],client=FakeUnitModel())

    def test_punctuation_edit_cannot_clear_untranslated_source_marker(self):
        from booktranslate.proofread import proofread_book
        from booktranslate.workflow import save_unit,resume_workflow
        parent=self.parent();child=proofread_book(parent['job'],prepare_only=True)
        with Store.open(child['job']) as s:
            record=s.db.execute('select * from workflow_units order by id limit 1').fetchone()
            unit=json.loads(record['payload'])
            save_unit(s,unit,{p['id']:p['source'] for p in unit['parts']},['untranslated_source'],['source_preserved_untranslated'],'test_fallback',2)
            first=unit['parts'][0]['id']
        class Editor(FakeUnitModel):
            def proofread(self,unit,texts,*a):return {k:v+'.' for k,v in texts.items()},[]
        result=resume_workflow(child['job'],client=Editor())
        with Store.open(child['job']) as s:
            row=next(r for r in s.rows() if r['id']==first)
            self.assertIn('untranslated_source',row['flags'])
        self.assertGreater(result['untranslated_units'],0)

    def test_interrupt_resume_does_not_repeat_completed_units(self):
        from booktranslate.proofread import proofread_book
        parent=self.parent();seen=[]
        class Interrupted(FakeUnitModel):
            def proofread(self,unit,texts,*a):
                if seen:raise RuntimeError('simulated interruption')
                seen.append(unit['id']);return texts,[]
        with self.assertRaisesRegex(RuntimeError,'interruption'):proofread_book(parent['job'],client=Interrupted())
        class Continue(FakeUnitModel):
            def proofread(self,unit,texts,*a):self.assert_unused=unit['id'] not in seen;self_outer.assertTrue(self.assert_unused);return texts,[]
        self_outer=self
        result=proofread_book(parent['job'],client=Continue())
        self.assertTrue(Path(result['output']).is_file())

    def test_final_model_is_strict_and_does_not_retranslate_fragments(self):
        from booktranslate.units import UnitModel,InvalidCandidate
        from booktranslate.model import Config
        model=UnitModel(Config());unit={'id':'u1','context':'context','parts':[{'id':'b1','source':'Revenue is 25%.'}]}
        with patch.object(model,'_generate',side_effect=InvalidCandidate('bad',{})) as generate,patch.object(model,'_plain_fragment',side_effect=AssertionError('fallback')):
            with self.assertRaises(InvalidCandidate):model.proofread(unit,{'b1':'Выручка 25%.'},{},[])
        self.assertTrue(generate.call_args.kwargs['final'])

    def test_ordinary_workflow_resumes_final_stage_without_running_repair_again(self):
        from booktranslate.workflow import workflow,resume_workflow
        first=[]
        class Interrupted(FakeUnitModel):
            def proofread(self,unit,texts,*args):
                if first and first[0]!=unit['id']:raise RuntimeError('stop after final warning')
                if not first:first.append(unit['id'])
                return texts,['uncertain wording']
        with self.assertRaisesRegex(RuntimeError,'final warning'):
            workflow(self.source(),self.root/'jobs',self.root/'out',client=Interrupted())
        job=next((self.root/'jobs').glob('auto-*'))
        class Continue(FakeUnitModel):
            def repair(self,*args,**kw):raise AssertionError('Late repair must not invalidate final checks')
        self.assertTrue(Path(resume_workflow(job,client=Continue())['output']).is_file())

    def test_suspicious_markup_is_escaped_in_report(self):
        from booktranslate.proofread import proofread_book
        parent=self.parent()
        class Editor(FakeUnitModel):
            def proofread(self,unit,texts,*a):return texts,['<script>alert(1)</script>']
        result=proofread_book(parent['job'],client=Editor())
        html=(Path(result['job'])/'proofread-report.html').read_text(encoding='utf8')
        self.assertNotIn('<script>alert(1)</script>',html);self.assertIn('&lt;script&gt;',html)
        self.assertIn('review.html#b',html)

    def test_warning_recheck_after_proofread_is_not_final_only(self):
        from booktranslate.proofread import proofread_book
        from booktranslate.recheck import recheck_book
        parent=self.parent();proof=proofread_book(parent['job'],client=FakeUnitModel())
        child=recheck_book(proof['job'],prepare_only=True)
        with Store.open(child['job']) as s:
            self.assertFalse(s.meta('workflow').get('final_only'))
            self.assertTrue(s.meta('recheck_origin'))
            self.assertIsNone(s.meta('proofread_origin'))
        completed=recheck_book(child['job'],client=FakeUnitModel())
        next_proof=proofread_book(completed['job'],prepare_only=True)
        with Store.open(next_proof['job']) as s:
            self.assertTrue(s.meta('proofread_origin'))
            self.assertIsNone(s.meta('recheck_origin'))


if __name__=='__main__':unittest.main()
