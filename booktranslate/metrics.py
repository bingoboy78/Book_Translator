"""Active stage durations: persisted across launches, never inferred from wall-clock gaps."""
from contextlib import closing,contextmanager
from datetime import datetime,timezone,timedelta
from pathlib import Path
import math
import sqlite3
import threading
import time
import uuid


STAGES={'prepare':'Подготовка и проверка модели','translate':'Первичный перевод',
        'review':'Проверка и редакционные исправления','repair':'Восстановление проблемных мест',
        'proofread':'Финальная вычитка','verify':'Сборка и проверка ресурсов'}


def utcnow():return datetime.now(timezone.utc).isoformat()


class TimingSession:
    def __init__(self,job,*,enabled=True,clock=None,interval=10,started=None):
        self.job=Path(job);self.enabled=enabled;self.clock=clock or time.perf_counter
        self.interval=interval;self.started=started;self.id=uuid.uuid4().hex
        self.lock=threading.RLock();self.stop=threading.Event();self.thread=None
        self.seconds={k:0.0 for k in STAGES};self.phase='prepare';self.finished=False;self.gap=False

    def __enter__(self):
        if not self.enabled:return self
        self.tick=self.clock() if self.started is None else self.started
        started_utc=(datetime.now(timezone.utc)-timedelta(seconds=max(0,self.clock()-self.tick))).isoformat()
        with closing(sqlite3.connect(self.job/'state.sqlite3')) as db,db:
            db.executescript('''CREATE TABLE IF NOT EXISTS timing_sessions(
                id TEXT PRIMARY KEY,started TEXT,finished TEXT,status TEXT,updated TEXT,
                prior_work_missing INTEGER DEFAULT 0,partial INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS timing_stages(
                session_id TEXT,phase TEXT,seconds REAL,PRIMARY KEY(session_id,phase));''')
            prior=self.started is None
            if not db.execute('SELECT 1 FROM timing_sessions LIMIT 1').fetchone():
                marker=db.execute("SELECT max(n) FROM workflow_events WHERE phase='recheck_started'").fetchone()[0] or 0
                prior=prior or bool(db.execute("SELECT 1 FROM workflow_events WHERE n>? AND phase IN ('translate','review','repair','source_fallback') LIMIT 1",(marker,)).fetchone())
            else:prior=False
            db.execute("UPDATE timing_sessions SET status='interrupted',partial=1 WHERE status='running'")
            db.execute('INSERT INTO timing_sessions(id,started,status,updated,prior_work_missing) VALUES(?,?,?,?,?)',
                       (self.id,started_utc,'running',utcnow(),int(prior)))
        self.checkpoint()
        if self.interval>0:
            self.thread=threading.Thread(target=self._heartbeat,daemon=True)
            self.thread.start()
        return self

    def _accrue(self):
        current=self.clock();self.seconds[self.phase]+=max(0,current-self.tick);self.tick=current

    def checkpoint(self,status='running'):
        if not self.enabled or self.finished:return
        with self.lock:
            if self.finished:return
            self._accrue()
            try:
                with closing(sqlite3.connect(self.job/'state.sqlite3',timeout=0.2)) as db,db:
                    db.executemany('INSERT OR REPLACE INTO timing_stages VALUES(?,?,?)',
                                   [(self.id,p,v) for p,v in self.seconds.items()])
                    stamp=utcnow()
                    db.execute('UPDATE timing_sessions SET status=?,updated=?,finished=?,partial=? WHERE id=?',
                               (status,stamp,stamp if status!='running' else None,0,self.id))
                self.gap=False
            except sqlite3.OperationalError:
                # Telemetry must not abort a book if SQLite is momentarily busy.
                # A later successful checkpoint recovers all accumulated time.
                self.gap=True

    def switch(self,phase):
        if not self.enabled:return
        if phase not in STAGES:raise ValueError('Unknown timing stage: '+phase)
        with self.lock:
            if self.finished:return
            self._accrue();self.phase=phase
        self.checkpoint()

    @contextmanager
    def section(self,phase):
        previous=self.phase;self.switch(phase)
        try:yield
        finally:self.switch(previous)

    def _heartbeat(self):
        while not self.stop.wait(self.interval):self.checkpoint()

    def finish(self,status):
        if not self.enabled or self.finished:return
        self.stop.set()
        if self.thread:self.thread.join(timeout=2)
        self.checkpoint(status)
        with self.lock:self.finished=True

    def __exit__(self,exc_type,exc,tb):
        self.finish('interrupted' if exc_type is KeyboardInterrupt else 'failed' if exc_type else 'stopped')


def timing_summary(job):
    with closing(sqlite3.connect((Path(job).resolve()/'state.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        scope='recheck' if db.execute("SELECT 1 FROM metadata WHERE key='recheck_origin'").fetchone() else 'book'
        unknown={'scope':scope,'active_seconds':None,'stage_seconds':{k:None for k in STAGES},
                 'sessions':0,'interrupted_sessions':0,'partial':True,'reason':'Время не измерялось для этого задания.'}
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='timing_sessions'").fetchone():return unknown
        sessions=db.execute('SELECT * FROM timing_sessions').fetchall()
        if not sessions:return unknown
        seconds={k:0.0 for k in STAGES}
        for row in db.execute('SELECT phase,sum(seconds) AS seconds FROM timing_stages GROUP BY phase'):
            if row['phase'] in seconds:seconds[row['phase']]=round(row['seconds'],3)
        partial=any(r['prior_work_missing'] or r['partial'] or r['status'] in ('running','interrupted') for r in sessions)
        return {'scope':scope,'active_seconds':round(sum(seconds.values()),3),'stage_seconds':seconds,
                'sessions':len(sessions),'interrupted_sessions':sum(r['status']=='interrupted' for r in sessions),
                'partial':partial,'reason':'Учтено только измеренное время; часть работы до обновления или аварийного завершения могла не попасть в учёт.' if partial else '',
                'started':min(r['started'] for r in sessions),'last_checkpoint':max(r['updated'] for r in sessions)}


def volume_summary(store,verification=None):
    doc=store.meta('document');rows=store.rows()
    translated=[r for r in rows if r['translation'] and r['status'] not in ('pending','error') and 'untranslated_source' not in r['flags']]
    characters=sum(len(r['source']) for r in translated)
    selected=doc.get('selected_pages',[]) if doc['format']=='pdf' else None
    processed=None
    if selected is not None:
        done={r['id'] for r in translated}
        processed=sum(all(bid in done for n in doc['nodes'] if n.get('page')==page for bid in node_ids(n)) for page in selected)
    origin=store.meta('recheck_origin')
    return {'format':doc['format'],'total_blocks':len(rows),'translated_blocks':len(translated),
            'source_characters':sum(len(r['source']) for r in rows),'translated_source_characters':characters,
            'source_pages':doc.get('source_pages') if selected is not None else None,
            'processed_source_pages':processed,'output_pages':(verification or {}).get('output_pages'),
            'estimated_text_pages':math.ceil(characters/1800),'characters_per_estimated_page':1800,
            'units':store.db.execute('SELECT count(*) FROM workflow_units').fetchone()[0],
            'recheck_units':len(origin['selected_units']) if origin else None}


def node_ids(node):
    yield from node.get('ids',[])
    for row in node.get('cells',[]):
        for cell in row:yield from cell.get('ids',[]) if isinstance(cell,dict) else cell


def duration(value):
    if value is None:return 'не измерялось'
    seconds=max(0,int(value+0.5));hours,seconds=divmod(seconds,3600);minutes,seconds=divmod(seconds,60)
    return f'{hours} ч {minutes:02} мин {seconds:02} с' if hours else f'{minutes} мин {seconds:02} с' if minutes else f'{seconds} с'


def summary_lines(result):
    timing=result.get('timing',{});volume=result.get('volume',{});lines=['Время и объём обработки']
    if timing.get('scope')=='recheck':lines.append('Повторная сверка готовой книги: '+str(volume.get('recheck_units','—'))+' отмеченных единиц.')
    if volume:
        if volume['format']=='pdf':lines.append(f"Обработано страниц исходного PDF: {volume['processed_source_pages']} из {volume['source_pages']}.")
        else:
            characters=f"{volume['translated_source_characters']:,}".replace(',',' ')
            lines.append(f"EPUB: фиксированных страниц нет. Переведено {characters} символов исходного текста. Объём в условных страницах (по 1800 символов): {volume['estimated_text_pages']}.")
        lines.append(f"Переведено текстовых блоков: {volume['translated_blocks']} из {volume['total_blocks']}; единиц перевода в книге: {volume['units']}.")
        if volume.get('output_pages') is not None:lines.append('Страниц в готовом PDF: '+str(volume['output_pages'])+'.')
    label='Измеренное активное время' if timing.get('partial') else 'Общее активное время'
    lines.append(label+': '+duration(timing.get('active_seconds')))
    stages=timing.get('stage_seconds',{})
    for phase,name in STAGES.items():lines.append(name+': '+duration(stages.get(phase)))
    if timing.get('reason'):lines.append(timing['reason'])
    lines.append('Паузы между запусками не учитываются. Время включает ожидание локальной модели и повторные попытки.')
    return lines
