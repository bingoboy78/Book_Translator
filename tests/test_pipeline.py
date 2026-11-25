import json
import tempfile
import unittest
from pathlib import Path
from fixtures import make_epub, make_pdf
try:
    from booktranslate.pipeline import prepare, run_job, status
    from booktranslate.translation import Ollama, TranslationError, build_prompt
    from booktranslate.model import Config
    from booktranslate.store import Store
    READY=True
except ImportError: READY=False


class FakeModel:
    def __init__(self, fail_after=None):self.calls=0;self.fail_after=fail_after
    def identity(self, model):return 'test-digest'
    def translate(self, source, context='', terms=()):
        if self.fail_after is not None and self.calls>=self.fail_after:raise TranslationError('offline')
        self.calls+=1
        return 'Перевод '+source, {'done_reason':'stop'}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(READY,'Pipeline not implemented')
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def test_resume_does_not_repeat_persisted_blocks_after_error(self):
        f=self.root/'s.epub';make_epub(f);job=self.root/'job'
        prepare(f,job,Config())
        with self.assertRaises(TranslationError):run_job(job,client=FakeModel(fail_after=2))
        with Store.open(job) as s:
            saved=[r['id'] for r in s.rows() if r['translation']]
        self.assertEqual(len(saved),2)
        model=FakeModel();run_job(job,client=model)
        self.assertEqual(status(job)['pending'],0)
        with Store.open(job) as s:
            for bid in saved:
                self.assertEqual(s.db.execute('SELECT count(*) FROM attempts WHERE block_id=?',(bid,)).fetchone()[0],1)

    def test_limit_is_resumable_and_changed_model_digest_is_rejected(self):
        f=self.root/'s.epub';make_epub(f);job=self.root/'job'
        prepare(f,job,Config());run_job(job,client=FakeModel(),limit=1)
        self.assertGreater(status(job)['pending'],0)
        other=FakeModel();other.identity=lambda model:'different-digest'
        with self.assertRaises(ValueError):run_job(job,client=other)

    def test_live_adapter_rejects_empty_or_length_stopped_answers(self):
        for data in [{'done':True,'done_reason':'length','message':{'content':'обрыв'}},
                     {'done':True,'done_reason':'stop','message':{'content':''}}]:
            client=Ollama(Config());client.request=lambda *a,**k:data
            with self.assertRaises(TranslationError):client.translate('Translate this paragraph.')

    def test_length_retries_once_without_context_and_rejects_partial_output(self):
        client=Ollama(Config());calls=[]
        def request(path,payload):
            calls.append(payload)
            if len(calls)==1:return {'done':True,'done_reason':'length','message':{'content':'обрыв'}}
            return {'done':True,'done_reason':'stop','message':{'content':'Изображения'}}
        client.request=request
        text,details=client.translate('images','Previous Russian: bad context')
        self.assertEqual(text,'Изображения')
        self.assertEqual(len(calls),2)
        self.assertNotIn('Previous Russian',calls[1]['messages'][0]['content'])
        self.assertEqual(details['recovery_reason'],'length')

    def test_prompt_echo_is_retried_and_flagged_if_persistent(self):
        from booktranslate.quality import assess
        echo='Пожалуйста, переведите следующий английский текст на русский язык: Cover'
        self.assertIn('editor_comment',assess('Cover',echo))
        client=Ollama(Config());calls=[]
        def request(path,payload):
            calls.append(payload)
            return {'done':True,'done_reason':'stop','message':{'content':echo}}
        client.request=request
        text,details=client.translate('Cover','context')
        self.assertEqual(len(calls),2)
        self.assertEqual(details['recovery_reason'],'prompt_echo')
        self.assertIn('editor_comment',assess('Cover',text))

    def test_length_retry_changes_sampling_and_preserves_failure_details(self):
        from booktranslate.translation import GenerationLimitError
        client=Ollama(Config());calls=[]
        def request(path,payload):
            calls.append(payload)
            return {'done':True,'done_reason':'length','message':{'content':'повтор'}}
        client.request=request
        with self.assertRaises(GenerationLimitError) as caught:client.translate('say')
        self.assertNotEqual(calls[0]['options']['temperature'],calls[1]['options']['temperature'])
        self.assertEqual(len(caught.exception.details['failed_attempts']),2)

    def test_one_length_failure_does_not_stop_following_blocks(self):
        from booktranslate.translation import GenerationLimitError
        f=self.root/'s.epub';make_epub(f);job=self.root/'job';prepare(f,job,Config())
        model=FakeModel();original=model.translate
        def translate(source,context='',terms=()):
            if model.calls==0:
                model.calls+=1
                raise GenerationLimitError('length',{'failed_attempts':[{'reason':'length'}]})
            return original(source,context,terms)
        model.translate=translate
        result=run_job(job,client=model,limit=3)
        self.assertEqual(result['errors'],1)
        with Store.open(job) as s:
            self.assertEqual(s.rows()[0]['status'],'error')
            self.assertTrue(s.rows()[2]['translation'])
            self.assertEqual(s.rows()[3]['status'],'pending')

    def test_prompt_budget_and_localhost_only(self):
        with self.assertRaises(ValueError):Ollama(Config(base_url='https://example.com'))
        with self.assertRaises(ValueError):build_prompt('a'*10000,'',[],Config(num_ctx=4096))
        prompt=build_prompt('The backlog is prioritized.','Product management',[],Config())
        self.assertTrue(prompt.endswith('\n\n\nThe backlog is prioritized.'))

    def test_prepare_existing_job_does_not_overwrite(self):
        f=self.root/'s.epub';make_epub(f);job=self.root/'job'
        prepare(f,job,Config());before=(job/'state.sqlite3').read_bytes()
        with self.assertRaises(FileExistsError):prepare(f,job,Config(model='other'))
        self.assertEqual((job/'state.sqlite3').read_bytes(),before)


if __name__=='__main__':unittest.main()
