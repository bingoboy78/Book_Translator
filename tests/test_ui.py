import io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from booktranslate.store import Store,JobLock
from booktranslate.model import Config,Block


class UiTests(unittest.TestCase):
    def setUp(self):
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();(self.root/'jobs').mkdir();(self.root/'translated').mkdir()
        self.source=self.root/'Книга, one.epub';self.source.write_bytes(b'book')

    def job(self,name='auto-001',phase='proofread',complete=False,untranslated=0,source=None):
        job=self.root/'jobs'/name;job.mkdir();(job/'workflow').mkdir()
        doc={'format':'epub','nodes':[],'pages':[],'title':'Книга'}
        with Store.create(job,source or self.source,Config(),doc,[Block('b1','Text','text','c1')]) as s:
            s.db.executescript("CREATE TABLE workflow_units(id TEXT PRIMARY KEY,translated INTEGER,review_pass INTEGER,flags TEXT,issues TEXT); INSERT INTO workflow_units VALUES('u1',1,2,'[]','[]'); CREATE TABLE final_checks(unit_id TEXT,state TEXT,changed INTEGER); INSERT INTO final_checks VALUES('u1','done',0);")
            out=self.root/'translated'/(name+'.epub');out.write_bytes(b'result')
            with s.db:
                s.set_meta('workflow',{'version':1,'phase':'complete' if complete else phase,'output_dir':str(out.parent),'result':{'state':'requires_review' if untranslated else 'complete','untranslated_units':untranslated,'output':str(out),'review_units':2 if untranslated else 0} if complete else {}})
                s.set_meta('created',name)
        return job

    def test_catalog_progress_and_distinct_final_outcomes(self):
        from booktranslate.ui_catalog import job_view
        j=self.job()
        with JobLock(j/'workflow'):
            view=job_view(self.root,j)
            self.assertEqual(view['status'],'running');self.assertEqual(view['phase'],'proofread')
            self.assertEqual((view['done'],view['total']),(1,1))
        self.assertEqual(job_view(self.root,j)['status'],'paused')
        incomplete=self.job('auto-002',complete=True,untranslated=3)
        self.assertEqual(job_view(self.root,incomplete)['status'],'incomplete')
        complete=self.job('auto-003',complete=True)
        self.assertEqual(job_view(self.root,complete)['status'],'complete')

    def test_external_queue_has_priority_and_latest_book_is_grouped(self):
        from booktranslate.ui_catalog import catalog,external_busy
        old=self.job('auto-001',complete=True);new=self.job('auto-002',phase='queued')
        q=new/'completion-queue';q.mkdir()
        with JobLock(q):
            self.assertTrue(external_busy(self.root))
            views=catalog(self.root);self.assertEqual(len(views),1);self.assertEqual(views[0]['id'],'auto-002')
            self.assertEqual(views[0]['status'],'queued')
        self.assertFalse(external_busy(self.root))

    def test_running_book_is_before_later_queued_book(self):
        from booktranslate.ui_catalog import catalog
        active=self.job('auto-001')
        other=self.root/'other.pdf';other.write_bytes(b'other')
        queued=self.job('auto-002',phase='queued',source=other);(queued/'completion-queue').mkdir()
        with JobLock(active/'workflow'),JobLock(queued/'completion-queue'):
            self.assertEqual([v['status'] for v in catalog(self.root)],['running','queued'])

    def test_queue_deduplicates_persists_and_rejects_changed_source(self):
        from booktranslate.ui_queue import TranslationQueue
        q=TranslationQueue(self.root);a=q.enqueue(self.source);b=q.enqueue(self.source)
        self.assertEqual(a['id'],b['id'])
        same=TranslationQueue(self.root);self.assertEqual(len(same.pending()),1)
        self.source.write_bytes(b'changed')
        calls=[];same.run_once(runner=lambda *a,**k:calls.append(1))
        self.assertFalse(calls);self.assertEqual(same.tasks()[0]['status'],'error')

    def test_queue_waits_then_executes_sequentially_and_recovers(self):
        from booktranslate.ui_queue import TranslationQueue
        q=TranslationQueue(self.root);first=q.enqueue(self.source)
        other=self.root/'next.pdf';other.write_bytes(b'next');q.enqueue(other)
        with patch('booktranslate.ui_queue.external_busy',return_value=True):
            self.assertFalse(q.run_once(runner=lambda *a,**k:self.fail('Must wait')))
        def runner(task,progress):
            progress('translate',1,2,'p1')
            return {'job':None,'state':'complete','output':None}
        self.assertTrue(q.run_once(runner=runner));self.assertEqual([t['status'] for t in q.tasks()].count('queued'),1)
        with q.connect() as db:db.execute("update tasks set status='running' where status='queued'")
        restarted=TranslationQueue(self.root);restarted.recover()
        self.assertEqual([t['status'] for t in restarted.tasks()].count('queued'),1)

    def test_http_local_guards_upload_and_safe_files(self):
        from booktranslate.ui_server import create_app
        app=create_app(self.root,csrf_token='test-secret');client=app.test_client();headers={'X-Translator-CSRF':'test-secret'}
        self.assertEqual(client.get('/').status_code,200)
        self.assertEqual(client.post('/api/start',json={'path':str(self.source)}).status_code,403)
        self.assertEqual(client.post('/api/start',json={'path':str(self.source)},headers={**headers,'Origin':'https://evil.example'}).status_code,403)
        self.assertEqual(client.get('/api/state',headers={'Host':'evil.example'}).status_code,403)
        self.assertEqual(client.post('/api/start',json={'path':str(self.source)},headers=headers).status_code,202)
        self.assertEqual(client.post('/api/upload',data={'file':(io.BytesIO(b'book2'),'Книга, 2.epub')},headers=headers).status_code,202)
        self.assertEqual(client.post('/api/upload',data={'file':(io.BytesIO(b'bad'),'secret.txt')},headers=headers).status_code,400)
        self.assertEqual(client.get('/files/auto-001/../../glossary.example.json').status_code,404)
        job=self.job(complete=True)
        with client.get('/api/jobs/auto-001/book') as response:self.assertEqual(response.status_code,200)
        self.assertEqual(client.get('/api/jobs/auto-001/secrets').status_code,404)

    def test_resume_checks_job_scope_and_completed_book_is_not_retranslated(self):
        from booktranslate.ui_queue import TranslationQueue
        q=TranslationQueue(self.root);job=self.job(complete=True)
        self.assertEqual(q.resume(job)['status'],'complete')
        self.assertFalse(q.pending())
        with self.assertRaises(ValueError):q.resume(self.root)

    def test_retry_reextracts_old_blocked_pdf_only_before_any_translation(self):
        from booktranslate.ui_queue import TranslationQueue
        from booktranslate.documents import EXTRACTION_REVISION
        job=self.job();q=TranslationQueue(self.root)
        with Store.open(job) as s:
            doc=s.meta('document');doc.update(format='pdf',pages=[{'page':1,'flags':['extraction_text_mismatch']}])
            with s.db:s.set_meta('document',doc);s.set_meta('extraction_revision',EXTRACTION_REVISION-1)
        result=q.resume(job)
        task=next(t for t in q.tasks() if t['id']==result['id'])
        self.assertEqual(task['kind'],'new');self.assertIsNone(task['job'])
        q.update(task['id'],status='error')
        with Store.open(job) as s:
            with s.db:s.db.execute("update blocks set translation='Сохранённый перевод' where id='b1'")
        result=q.resume(job)
        task=next(t for t in q.tasks() if t['id']==result['id'])
        self.assertEqual(task['kind'],'resume');self.assertEqual(task['job'],str(job))

    def test_queue_runs_real_workflow_with_fake_model_and_exposes_result(self):
        from booktranslate.ui_queue import TranslationQueue
        from booktranslate.ui_server import create_app
        from booktranslate.workflow import workflow
        from fixtures import make_epub
        from test_workflow import FakeUnitModel
        make_epub(self.source);q=TranslationQueue(self.root);q.enqueue(self.source)
        def run(task,progress):return workflow(task['source'],self.root/'jobs',self.root/'translated',client=FakeUnitModel(),progress=progress)
        self.assertTrue(q.run_once(runner=run))
        task=q.tasks()[0];self.assertEqual(task['status'],'done');self.assertTrue(task['job'])
        state=create_app(self.root,csrf_token='test-secret').test_client().get('/api/state').get_json()
        self.assertEqual(len(state['books']),1)
        view=state['books'][0]
        self.assertIn(view['status'],('complete','warning'))
        self.assertTrue(view['output']);self.assertTrue(view['reports']['proofread-report.html'])
        self.assertIn('proofread',view['timing']['stage_seconds'])

    def test_legacy_logs_and_reports_are_served_without_arbitrary_paths(self):
        from booktranslate.ui_server import create_app
        job=self.job(complete=True);(job/'review.html').write_text('<p>Review</p>',encoding='utf8')
        (job/'report.json').write_text('{"issues":[]}',encoding='utf8')
        (job/'assets').mkdir();(job/'assets'/'page.png').write_bytes(b'fake PNG')
        app=create_app(self.root,csrf_token='secret');client=app.test_client()
        with client.get('/files/auto-001/review.html') as response:self.assertEqual(response.status_code,200)
        with client.get('/files/auto-001/report.json') as response:self.assertEqual(response.status_code,200)
        self.assertEqual(client.get('/files/auto-001/state.sqlite3').status_code,404)
        self.assertEqual(client.get('/files/auto-001/assets/../../../secret.png').status_code,404)

    def test_old_queue_error_does_not_override_active_or_successful_retry(self):
        from booktranslate.ui_server import create_app
        from booktranslate.ui_queue import TranslationQueue
        job=self.job();q=TranslationQueue(self.root)
        orphan=q.enqueue(self.source);q.update(orphan['id'],status='error',error='old preparation failure')
        first=q.enqueue(self.source)
        q.update(first['id'],job=str(job),status='error',error='old failure')
        second=q.enqueue(self.source);q.update(second['id'],job=str(job),status='running')
        client=create_app(self.root,csrf_token='secret').test_client()
        with JobLock(job/'workflow'):
            self.assertEqual(client.get('/api/state').get_json()['books'][0]['status'],'running')
        with Store.open(job) as s:
            w=s.meta('workflow');w['phase']='complete';w['result']={'state':'complete','output':str(self.root/'translated'/'auto-001.epub')}
            with s.db:s.set_meta('workflow',w)
        q.update(second['id'],status='done')
        books=client.get('/api/state').get_json()['books']
        self.assertEqual(len(books),1);self.assertEqual(books[0]['status'],'complete')

    def test_queued_and_running_books_support_stop_pause_and_cancel(self):
        from booktranslate.ui_server import create_app
        from booktranslate.workflow import workflow
        from fixtures import make_epub
        from test_workflow import FakeUnitModel
        make_epub(self.source)
        app=create_app(self.root,csrf_token='secret');client=app.test_client();headers={'X-Translator-CSRF':'secret'}
        queue=app.extensions['translator_queue']
        # 1. Cancel a queued task before execution
        started=client.post('/api/start',json={'path':str(self.source)},headers=headers).get_json()
        self.assertEqual(len(queue.pending()),1)
        self.assertEqual(client.post(f"/api/books/{started['focus_id']}/cancel").status_code,403)
        cancelled=client.post(f"/api/books/{started['focus_id']}/cancel",headers=headers).get_json()
        self.assertEqual(cancelled['status'],'cancelled')
        self.assertEqual(len(queue.pending()),0)
        self.assertEqual(client.get('/api/state').get_json()['books'][0]['status'],'cancelled')

        # 2. Cooperative stop during running workflow saves progress as paused and resumes cleanly
        calls=0;testcase=self
        class StoppingModel(FakeUnitModel):
            def translate(self,unit,*args):
                nonlocal calls
                calls+=1
                if calls==1:
                    task=next(t for t in queue.tasks() if t['status']=='running')
                    resp=client.post(f"/api/books/task-{task['id']}/stop",headers=headers)
                    testcase.assertEqual(resp.status_code,200)
                return super().translate(unit,*args)

        resumed=client.post(f"/api/tasks/{started['id']}/retry",headers=headers).get_json()
        with patch('booktranslate.workflow.Ollama'),patch('booktranslate.workflow.select_installed_model',return_value='translategemma:12b'),patch('booktranslate.workflow.UnitModel',side_effect=lambda *a,**k:StoppingModel()):
            self.assertTrue(queue.run_once())
        task=next(t for t in queue.tasks() if t['id']==resumed['id'])
        self.assertEqual(task['status'],'paused')
        jid=Path(task['job']).name
        self.assertEqual(client.get('/api/state').get_json()['books'][0]['status'],'paused')

        # 3. Cancel paused job, then resume to completion
        self.assertEqual(client.post(f'/api/books/{jid}/cancel',headers=headers).get_json()['status'],'cancelled')
        self.assertEqual(client.get('/api/state').get_json()['books'][0]['status'],'cancelled')
        self.assertEqual(client.post(f'/api/jobs/{jid}/resume',headers=headers).status_code,202)
        with patch('booktranslate.workflow.UnitModel',side_effect=lambda *a,**k:FakeUnitModel()):
            self.assertTrue(queue.run_once())
        books=client.get('/api/state').get_json()['books']
        self.assertIn(books[0]['status'],('complete','warning'))

    def test_custom_output_dir_separates_books_from_app_data(self):
        from booktranslate.ui_server import create_app
        from fixtures import make_epub
        from test_workflow import FakeUnitModel
        make_epub(self.source)
        custom_out=self.root.parent/'documents_out'
        app=create_app(self.root,csrf_token='secret',output_dir=custom_out);client=app.test_client();headers={'X-Translator-CSRF':'secret'}
        queue=app.extensions['translator_queue']
        client.post('/api/start',json={'path':str(self.source)},headers=headers)
        with patch('booktranslate.workflow.Ollama'),patch('booktranslate.workflow.select_installed_model',return_value='translategemma:12b'),patch('booktranslate.workflow.UnitModel',side_effect=lambda *a,**k:FakeUnitModel()):
            self.assertTrue(queue.run_once())
        books=client.get('/api/state').get_json()['books']
        out_path=Path(books[0]['output'])
        self.assertTrue(out_path.is_file())
        self.assertTrue(out_path.resolve().is_relative_to(custom_out.resolve()))
        resp=client.get(f"/api/jobs/{books[0]['id']}/book")
        self.assertEqual(resp.status_code,200)
        resp.close()


if __name__=='__main__':unittest.main()
