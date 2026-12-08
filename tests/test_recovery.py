"""Fault injection for unattended first pass, repair queue and honest publication."""
import json
import re
from pathlib import Path
from unittest.mock import patch
import test_workflow as fixtures
from test_workflow import FakeUnitModel
from booktranslate.store import Store
from booktranslate.translation import TranslationError, GenerationLimitError
from booktranslate.units import UnitModel, InvalidCandidate
from booktranslate.model import Config
import booktranslate.workflow as workflow
import unittest


class RecoveryWorkflowTests(unittest.TestCase):
    setUp=fixtures.UnitTests.setUp
    source=fixtures.WorkflowTests.source

    def test_first_pass_finishes_before_failed_units_are_recovered(self):
        order=[]
        class Once(FakeUnitModel):
            def translate(self,unit,*args):
                order.append(('translate',unit['id']))
                if len(order)==1:raise GenerationLimitError('length',{})
                return super().translate(unit,*args)
            def repair(self,unit,*args,**kwargs):
                order.append(('repair',unit['id']))
                return super().repair(unit,*args,**kwargs)
        messages=[]
        result=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=Once(),progress=lambda *args:messages.append(args))
        with Store.open(result['job']) as s:
            from booktranslate.units import model_parts
            total=sum(bool(model_parts(json.loads(r[0]))) for r in s.db.execute('select payload from workflow_units'))
            self.assertEqual(len([x for x in order[:total] if x[0]=='translate']),total)
            self.assertEqual(order[total][0],'repair')
            self.assertTrue(all(r['translation'] for r in s.rows()))
            self.assertGreater(s.db.execute("select count(*) from workflow_events where phase='translate' and accepted=0").fetchone()[0],0)
        self.assertTrue(any(x[0]=='deferred' for x in messages))
        self.assertEqual(result['untranslated_units'],0)
        self.assertTrue(Path(result['output']).exists())

    def test_review_generation_limit_does_not_stop_other_units(self):
        class EditorError(FakeUnitModel):
            def review(self,*args):
                self.reviews+=1
                raise GenerationLimitError('length',{})
        client=EditorError()
        result=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=client)
        self.assertTrue(Path(result['output']).exists())
        self.assertGreater(client.reviews,2)
        self.assertGreater(client.repairs,0)

    def test_exhausted_model_keeps_source_and_marks_untranslated_in_result(self):
        class Broken(FakeUnitModel):
            def translate(self,*args):raise TranslationError('invalid response')
            def repair(self,*args,**kwargs):raise TranslationError('invalid response')
        result=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=Broken())
        self.assertEqual(result['state'],'requires_review')
        self.assertGreater(result['untranslated_units'],0)
        with Store.open(result['job']) as s:
            fallback=[r for r in s.rows() if 'untranslated_source' in r['flags']]
            self.assertTrue(fallback)
            self.assertTrue(all(r['translation']==r['source'] and r['status']=='needs_review' for r in fallback))
            self.assertTrue(all(r['translation'] for r in s.rows()))
            self.assertTrue(all(r[0]<=2 for r in s.db.execute('select attempts from workflow_recovery')))
        report=(Path(result['job'])/'workflow-report.html').read_text(encoding='utf8')
        self.assertIn('Сохранены исходные фрагменты',report)

    def test_unrepairable_number_loss_preserves_original_instead_of_corruption(self):
        class Lost(FakeUnitModel):
            def translate(self,unit,*args):
                texts,notes=super().translate(unit,*args)
                return {k:v.replace('25%','') if re.search('[A-Za-z]',v) else v for k,v in texts.items()},notes
            def repair(self,unit,profile,terms,*args,**kwargs):return self.translate(unit,profile,terms)
        result=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=Lost())
        self.assertGreater(result['untranslated_units'],0)
        with Store.open(result['job']) as s:
            numeric=[r for r in s.rows() if '25%' in r['source']]
            self.assertTrue(all('25%' in r['translation'] for r in numeric))

    def test_interrupt_during_repair_resumes_checkpoint_without_repeating_first_pass(self):
        order=[]
        class Interrupted(FakeUnitModel):
            def review(self,unit,texts,*args):return texts,['needs repair']
            def repair(self,unit,*args,**kwargs):
                order.append(unit['id'])
                if len(order)==2:raise RuntimeError('repair interrupted')
                return super().repair(unit,*args,**kwargs)
        with self.assertRaisesRegex(RuntimeError,'repair interrupted'):
            workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=Interrupted())
        job=next((self.root/'jobs').glob('auto-*'))
        class Resume(FakeUnitModel):
            def repair(self,unit,*args,**kwargs):
                self.assertion=unit['id']!=order[0]
                if not self.assertion:raise AssertionError('completed repair repeated')
                return super().repair(unit,*args,**kwargs)
        client=Resume();result=workflow.resume_workflow(job,client=client)
        self.assertEqual(client.calls,0)
        self.assertTrue(Path(result['output']).exists())

    def test_late_missing_unit_repair_is_not_reviewed_again_after_staging(self):
        class Late(FakeUnitModel):
            def translate(self,unit,*args):
                if any('Revenue 25%' in p['source'] for p in unit['parts']):raise TranslationError('initial failed')
                return super().translate(unit,*args)
            def repair(self,unit,*args,**kwargs):
                if any('Revenue 25%' in p['source'] for p in unit['parts']) and kwargs['attempt']==1:
                    raise InvalidCandidate('first repair failed')
                return super().repair(unit,*args,**kwargs)
        with patch.object(workflow,'verify_output',side_effect=RuntimeError('after staging')):
            with self.assertRaisesRegex(RuntimeError,'after staging'):
                workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=Late())
        job=next((self.root/'jobs').glob('auto-*'))
        client=FakeUnitModel();result=workflow.resume_workflow(job,client=client)
        self.assertEqual((client.calls,client.reviews,client.repairs),(0,0,0))
        self.assertTrue(Path(result['output']).exists())

    def test_non_loss_extra_number_keeps_russian_and_targets_proofread_in_fast_mode(self):
        epub=self.root/'extra_num.epub'
        from test_fast_workflow import custom_epub
        custom_epub(epub,['The system uses no labeled examples.', 'Second clean sentence.'])
        class AddsZero(FakeUnitModel):
            def __init__(self):
                super().__init__();self.proofed=[]
            def translate(self,unit,*args):
                self.calls+=1
                out={}
                for p in unit['parts']:
                    out[p['id']]='Система не использует размеченные примеры (0).' if 'labeled' in p['source'] else 'Второе чистое предложение.'
                return out,[]
            def repair(self,unit,profile,terms,*args,**kwargs):
                self.repairs+=1
                return {p['id']:'Система не использует размеченные примеры (0).' for p in unit['parts']},[]
            def proofread(self,unit,texts,*args):
                self.proofed.append(unit['id'])
                return {p['id']:'Система не использует размеченные примеры.' if 'labeled' in p['source'] else texts[p['id']] for p in unit['parts']},[]
        client=AddsZero()
        res=workflow.workflow(epub,self.root/'jobs',self.root/'out',client=client,mode='fast')
        self.assertEqual(res['untranslated_units'],0)
        self.assertEqual(len(client.proofed),1)


class NativeRecoveryTests(unittest.TestCase):
    def test_signed_values_are_protected_and_sign_loss_is_detected(self):
        from booktranslate.quality import assess
        model=UnitModel(Config())
        model.ollama.translate=lambda source,*args,**kwargs:('Баланс '+re.search(r'ZXQ\w+QXZ',source).group()+' долларов.',{})
        for amount in ('-25','+25','−25','-5,000','-$25','+$25','$-25','-€5,000','− $25'):
            source='Balance was '+amount+' dollars.'
            texts,_=model.repair({'id':'u','parts':[{'id':'a','source':source}],'context':''},{},[],[])
            self.assertIn(amount,texts['a'])
        self.assertIn('numbers_changed',assess('Balance was -25 dollars.','Баланс составил 25 долларов.'))
        self.assertIn('numbers_changed',assess('Balance was -$25.','Баланс составил 25 долларов.'))
        self.assertNotIn('numbers_changed',assess('Balance was -$5,000.','Баланс составил −5 000 долларов.'))
        self.assertNotIn('numbers_changed',assess('Balance was -5,000 dollars.','Баланс составил −5 000 долларов.'))
        self.assertNotIn('numbers_changed',assess('Between 10-20 items.','От 10 до 20 элементов.'))

    def test_malformed_message_is_a_recoverable_model_error(self):
        model=UnitModel(Config())
        model.ollama.request=lambda *args:{'done':True,'done_reason':'stop','message':None}
        with self.assertRaises(TranslationError):
            model.repair({'id':'u','parts':[{'id':'a','source':'Revenue rose.'}],'context':''},{},[],[])

    def test_json_array_response_is_a_recoverable_model_error(self):
        model=UnitModel(Config())
        model.ollama.request=lambda *args:[]
        with self.assertRaises(TranslationError):
            model.translate({'id':'u','parts':[{'id':'a','source':'Revenue rose.'}],'context':''},{},[])

    def test_native_repair_protects_numbers_urls_references_and_preserves_ids(self):
        model=UnitModel(Config(num_ctx=8192,num_predict=4096));calls=[]
        def translate(source,context,terms,**kwargs):
            calls.append(source)
            return 'Выручка '+source.replace('Revenue','').strip(),{'done_reason':'stop'}
        model.ollama.translate=translate
        unit={'id':'u','parts':[{'id':'a','source':'Revenue 25% [12] https://example.com.'},{'id':'b','source':'[9]'}],'context':'full paragraph'}
        texts,notes=model.repair(unit,{},[],['numbers_changed'])
        self.assertEqual(set(texts),{'a','b'})
        self.assertIn('25%',texts['a']);self.assertIn('[12]',texts['a'])
        self.assertIn('https://example.com.',texts['a'])
        self.assertEqual(texts['b'],'[9]')
        self.assertNotIn('25%',calls[0])
        self.assertNotIn('ZXQ',texts['a'])

    def test_native_repair_rejects_missing_placeholder_without_inventing_numbers(self):
        model=UnitModel(Config())
        model.ollama.translate=lambda *args,**kwargs:('Выручка выросла.',{})
        unit={'id':'u','parts':[{'id':'a','source':'Revenue rose by 25%.'}],'context':''}
        with self.assertRaisesRegex(InvalidCandidate,'protected|защищ'):
            model.repair(unit,{},[],['numbers_changed'])

    def test_shorter_repair_chunks_keep_all_source_words_and_dropcap(self):
        model=UnitModel(Config());seen=[]
        def translate(source,*args,**kwargs):seen.append(source);return 'Текст '+source,{}
        model.ollama.translate=translate
        unit={'id':'u','parts':[{'id':'a','source':'I'},{'id':'b','source':'t is useful. '+('Long sentence here. '*30)}],
              'context':'','dropcap':['a','b'],'dropcap_gap':''}
        texts,_=model.repair(unit,{},[],[],attempt=2)
        self.assertGreater(len(seen),2)
        self.assertEqual(''.join(seen),'It is useful. '+('Long sentence here. '*30))
        self.assertTrue(texts['a'] and texts['b'])

    def test_repair_falls_back_to_plain_when_numeric_placeholders_fail(self):
        model=UnitModel(Config())
        calls=[]
        def translate(source,*args,**kwargs):
            calls.append(source)
            if 'ZXQ' in source:
                return 'Выручка выросла.',{}
            return 'Выручка выросла на 25% и детали на '+source.split('at ')[-1],{}
        model.ollama.translate=translate
        unit={'id':'u','parts':[{'id':'a','source':'Revenue rose by 25% and details at hi@example.com.'}],'context':''}
        texts,_=model.repair(unit,{},[],['numbers_changed'])
        self.assertEqual(len(calls),2)
        self.assertIn('25%',texts['a'])
        self.assertIn('hi@example.com',texts['a'])

    def test_zwsp_urls_single_letter_and_split_ipa_are_protected(self):
        from booktranslate.units import model_parts,unexpected_markup,validate_result
        for raw in (
            'https:/\u200b/\u200btheconversation.\u200bcom/\u200bchinas-social-credit-system',
            'www.\u200bjohnkay.\u200bcom',
        ):
            unit={'id':'u1','parts':[{'id':'a','source':raw}]}
            self.assertEqual(model_parts(unit),[])
            texts,_=UnitModel(Config())._generate(unit,{},[])
            self.assertEqual(texts['a'],raw)
        ipa_unit={'id':'u2','parts':[{'id':'a','source':'/r'},{'id':'b','source':'əˈ'},{'id':'c','source':'zily'},{'id':'d','source':'ə'},{'id':'e','source':'ns/'}]}
        self.assertEqual(model_parts(ipa_unit),[])
        texts,_=validate_result(ipa_unit,{'parts':[],'issues':[]})
        self.assertEqual(texts['a'],'/r')
        index_letter={'id':'u3','parts':[{'id':'a','source':'U'}]}
        self.assertEqual(model_parts(index_letter),[])
        self.assertEqual(model_parts({'id':'u4','parts':[{'id':'a','source':'I'},{'id':'b','source':' want to read.'}]})[0]['source'],'I')
        self.assertFalse(unexpected_markup('<p><b>Title</b></p><p>Text','<p><b>Заголовок</b></p><p>Текст</p>'))
        self.assertTrue(unexpected_markup('<p>Text','<p>Текст</p><script>x</script>'))


if __name__=='__main__':unittest.main()
