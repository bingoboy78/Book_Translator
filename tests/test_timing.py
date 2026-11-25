import json
from pathlib import Path
from unittest.mock import patch
import unittest
import test_workflow as fixtures
from test_workflow import FakeUnitModel
from booktranslate.store import Store
import booktranslate.workflow as workflow


class Clock:
    def __init__(self):self.value=100.0
    def __call__(self):return self.value
    def add(self,seconds):self.value+=seconds


class TimingTests(unittest.TestCase):
    setUp=fixtures.UnitTests.setUp
    source=fixtures.WorkflowTests.source

    def job(self):
        result=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=FakeUnitModel(),max_units=1)
        return Path(result['job'])

    def test_sessions_sum_stages_without_time_between_runs(self):
        from booktranslate.metrics import TimingSession,timing_summary
        job=self.job();clock=Clock()
        # Isolate the timer from the workflow's own measurements in this test.
        with Store.open(job) as s:
            s.db.execute('delete from timing_stages');s.db.execute('delete from timing_sessions');s.db.commit()
        with TimingSession(job,clock=clock,interval=0) as timer:
            clock.add(2);timer.switch('translate');clock.add(30)
            with timer.section('repair'):clock.add(7)
            clock.add(10);timer.finish('paused')
        clock.add(9000)
        with TimingSession(job,clock=clock,interval=0) as timer:
            timer.switch('review');clock.add(20);timer.finish('complete')
        summary=timing_summary(job)
        self.assertEqual(summary['stage_seconds']['prepare'],2)
        self.assertEqual(summary['stage_seconds']['translate'],40)
        self.assertEqual(summary['stage_seconds']['repair'],7)
        self.assertEqual(summary['stage_seconds']['review'],20)
        self.assertEqual(summary['active_seconds'],69)
        self.assertEqual(summary['sessions'],2)

    def test_running_session_on_restart_marks_lost_tail_as_partial(self):
        from booktranslate.metrics import TimingSession,timing_summary
        job=self.job();clock=Clock()
        timer=TimingSession(job,clock=clock,interval=0);timer.__enter__()
        timer.switch('translate');clock.add(5);timer.checkpoint()
        # Simulate process death: no finish() or __exit__ in the old process.
        clock.add(1000)
        with TimingSession(job,clock=clock,interval=0) as next_timer:
            clock.add(3);next_timer.finish('complete')
        summary=timing_summary(job)
        self.assertTrue(summary['partial'])
        self.assertGreaterEqual(summary['interrupted_sessions'],1)
        self.assertLess(summary['active_seconds'],100)

    def test_whole_workflow_reports_stage_times_volume_and_cached_reuse(self):
        from booktranslate.metrics import summary_lines
        clock=Clock()
        class Timed(FakeUnitModel):
            def translate(self,*args):clock.add(5);return super().translate(*args)
            def review(self,*args):clock.add(3);return super().review(*args)
            def repair(self,*args,**kwargs):clock.add(7);return super().repair(*args,**kwargs)
        client=Timed()
        with patch('booktranslate.metrics.time.perf_counter',clock):
            result=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=client)
            self.assertEqual(result['timing']['stage_seconds']['translate'],client.calls*5)
            self.assertEqual(result['timing']['stage_seconds']['review'],client.reviews*3)
            self.assertEqual(result['timing']['stage_seconds']['repair'],client.repairs*7)
            self.assertGreater(result['volume']['translated_blocks'],0)
            self.assertIsNone(result['volume']['source_pages'])
            self.assertGreater(result['volume']['estimated_text_pages'],0)
            first=result['timing'];clock.add(10000)
            second=workflow.resume_workflow(result['job'],client=client)
            self.assertEqual(first,second['timing'])
        self.assertIn('Первичный перевод', '\n'.join(summary_lines(result)))
        html=(Path(result['job'])/'workflow-report.html').read_text(encoding='utf8')
        self.assertIn('Время и объём обработки',html)
        self.assertIn('условных страниц',html)

    def test_legacy_complete_book_reports_unknown_time_instead_of_zero(self):
        from booktranslate.metrics import timing_summary,summary_lines
        result=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=FakeUnitModel())
        with Store.open(result['job']) as s:
            s.db.execute('drop table timing_stages');s.db.execute('drop table timing_sessions');s.db.commit()
        summary=timing_summary(result['job'])
        self.assertIsNone(summary['active_seconds'])
        self.assertTrue(summary['partial'])
        text='\n'.join(summary_lines(dict(result,timing=summary)))
        self.assertIn('не измерялось',text)

    def test_recheck_does_not_inherit_parent_translation_time(self):
        from booktranslate.recheck import recheck_book
        from booktranslate.metrics import TimingSession,timing_summary
        parent=workflow.workflow(self.source(),self.root/'jobs',self.root/'out',client=FakeUnitModel())
        clock=Clock()
        with TimingSession(parent['job'],clock=clock,interval=0) as timer:
            timer.switch('translate');clock.add(700);timer.finish('complete')
        child=recheck_book(parent['job'],prepare_only=True)
        summary=timing_summary(child['job'])
        self.assertLess(summary['active_seconds'],700)
        self.assertEqual(summary['stage_seconds']['translate'],0)
        result=recheck_book(child['job'],client=FakeUnitModel())
        self.assertEqual(result['timing']['scope'],'recheck')
        self.assertLess(result['timing']['active_seconds'],700)
        self.assertEqual(result['timing']['stage_seconds']['translate'],0)

    def test_pdf_volume_uses_real_source_pages(self):
        from fixtures import make_pdf
        source=self.root/'source.pdf';make_pdf(source)
        result=workflow.workflow(source,self.root/'jobs',self.root/'out',client=FakeUnitModel())
        self.assertEqual(result['volume']['source_pages'],1)
        self.assertEqual(result['volume']['processed_source_pages'],1)
        self.assertGreaterEqual(result['volume']['output_pages'],1)

    def test_heartbeat_persists_long_running_stage_before_it_finishes(self):
        import threading
        from booktranslate.metrics import TimingSession
        job=self.job();clock=Clock();saved=threading.Event()
        with TimingSession(job,clock=clock,interval=0.01) as timer:
            timer.switch('translate');original=timer.checkpoint
            def checkpoint(*args):
                original(*args)
                with Store.open(job) as s:
                    row=s.db.execute("select seconds from timing_stages where session_id=? and phase='translate'",(timer.id,)).fetchone()
                    if row and row[0]>=8:saved.set()
            timer.checkpoint=checkpoint
            clock.add(8)
            self.assertTrue(saved.wait(3),'Long-running model wait was not persisted')
            self.assertFalse(timer.finished)
            timer.finish('complete')
        self.assertFalse(timer.thread.is_alive())

    def test_temporary_busy_database_recovers_all_seconds_without_partial_warning(self):
        import sqlite3
        from booktranslate.metrics import TimingSession,timing_summary
        job=self.job();clock=Clock()
        with TimingSession(job,clock=clock,interval=0) as timer:
            timer.switch('translate');clock.add(5)
            with patch('booktranslate.metrics.sqlite3.connect',side_effect=sqlite3.OperationalError('busy')):
                timer.checkpoint()
            clock.add(3);timer.finish('complete')
        summary=timing_summary(job)
        self.assertFalse(summary['partial'])
        with Store.open(job) as s:
            row=s.db.execute("select seconds from timing_stages where session_id=? and phase='translate'",(timer.id,)).fetchone()
            self.assertEqual(row[0],8)


if __name__=='__main__':unittest.main()
