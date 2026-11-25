"""Durable UI queue. Existing CLI workers and the PDF continuation keep priority."""
from contextlib import closing
from pathlib import Path
import json,sqlite3,threading,uuid
from .model import sha256
from .store import now
from .ui_catalog import external_busy,scoped_job,job_view,catalog


def needs_pdf_reextraction(job):
    """Only rebuild obsolete, blocked preparations with no saved translation."""
    from .documents import EXTRACTION_REVISION
    with closing(sqlite3.connect((Path(job)/'state.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        meta={k:json.loads(v) for k,v in db.execute('select key,value from metadata')}
        doc=meta.get('document',{})
        blocked=any(set(p.get('flags',[]))&{'ocr_required','ocr_unavailable','extraction_text_mismatch'} for p in doc.get('pages',[]))
        return (doc.get('format')=='pdf' and (meta.get('extraction_revision') or 0)<EXTRACTION_REVISION and blocked
                and not db.execute('select 1 from blocks where translation is not null limit 1').fetchone())


class ClosingConnection(sqlite3.Connection):
    def __exit__(self,*args):
        try:return super().__exit__(*args)
        finally:self.close()


class TranslationQueue:
    def __init__(self,root):
        self.root=Path(root).resolve();self.data=self.root/'ui-data';self.data.mkdir(exist_ok=True)
        (self.root/'logs').mkdir(exist_ok=True);(self.root/'jobs').mkdir(exist_ok=True)
        self.stop=threading.Event();self.thread=None
        with self.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,kind TEXT,source TEXT,
                source_hash TEXT,job TEXT,status TEXT,created TEXT,updated TEXT,progress TEXT,
                error TEXT,result TEXT,log TEXT)''')
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_pending_book ON tasks(source_hash) WHERE status IN ('queued','running')")

    def connect(self):
        db=sqlite3.connect(self.data/'queue.sqlite3',timeout=5,factory=ClosingConnection);db.row_factory=sqlite3.Row
        return db

    def tasks(self):
        with closing(self.connect()) as db:return [dict(r) for r in db.execute('select * from tasks order by created')]

    def pending(self):return [t for t in self.tasks() if t['status'] in ('queued','running')]

    def enqueue(self,source,job=None):
        source=Path(str(source).strip().strip('"')).resolve()
        if not source.is_file():raise ValueError('Исходный файл не найден. Укажите полный путь или выберите файл.')
        if source.suffix.lower() not in ('.pdf','.epub'):raise ValueError('Поддерживаются PDF и EPUB. Word/DOCX пока не поддерживается.')
        digest=sha256(source)
        for existing in catalog(self.root,grouped=False):
            if existing['source_hash']==digest and existing['status'] in ('running','queued'):
                return {'id':existing['id'],'status':existing['status'],'message':'Эта книга уже обрабатывается или ожидает очереди.'}
        token=uuid.uuid4().hex;stamp=now();log=str(self.root/'logs'/('ui-'+token+'.log'))
        with closing(self.connect()) as db,db:
            old=db.execute("select * from tasks where source_hash=? and status in ('queued','running')",(digest,)).fetchone()
            if old:return dict(old)
            try:
                db.execute('insert into tasks values(?,?,?,?,?,?,?,?,?,?,?,?)',(token,'resume' if job else 'new',str(source),digest,str(job) if job else None,'queued',stamp,stamp,'{}',None,None,log))
            except sqlite3.IntegrityError:
                return dict(db.execute("select * from tasks where source_hash=? and status in ('queued','running')",(digest,)).fetchone())
        return {'id':token,'status':'queued','message':'Книга добавлена в очередь.'}

    def resume(self,job):
        job=scoped_job(self.root,job);view=job_view(self.root,job)
        if view['status'] in ('complete','warning','incomplete','running','queued'):
            return {'id':job.name,'status':view['status'],'message':'Показано сохранённое состояние книги.'}
        return self.enqueue(view['source'],job=None if needs_pdf_reextraction(job) else job)

    def recover(self):
        with closing(self.connect()) as db,db:
            db.execute("update tasks set status='queued',updated=? where status='running'",(now(),))

    def update(self,token,**values):
        allowed={'status','job','progress','error','result'}
        if not set(values)<=allowed:raise ValueError('Invalid queue fields')
        values['updated']=now()
        with closing(self.connect()) as db,db:
            db.execute('update tasks set '+','.join(k+'=?' for k in values)+' where id=?',[*values.values(),token])

    def run_once(self,runner=None):
        if external_busy(self.root):return False
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("select * from tasks where status='queued' order by created limit 1").fetchone()
            if not row:return False
            task=dict(row);db.execute("update tasks set status='running',updated=? where id=?",(now(),task['id']))
        def progress(phase,index,total,location):
            fields={'progress':json.dumps({'phase':phase,'done':index,'total':total,'location':location},ensure_ascii=False)}
            path=Path(str(location))
            if phase=='prepare' and (path/'state.sqlite3').is_file() and path.resolve().parent==self.root/'jobs':fields['job']=str(path.resolve())
            self.update(task['id'],**fields)
            with open(task['log'],'a',encoding='utf8') as log:log.write(f'{now()} · {phase}: {index}/{total} · {location}\n')
        try:
            if sha256(task['source'])!=task['source_hash']:raise ValueError('Исходный файл изменился после добавления в очередь. Выберите его заново.')
            if runner:result=runner(task,progress)
            else:
                from .workflow import workflow,resume_workflow
                from .progress import ProgressReporter
                with ProgressReporter(write=lambda message:self.log(task,message)) as heartbeat:
                    def report(*args):progress(*args);heartbeat(*args)
                    result=(resume_workflow(task['job'],progress=report) if task['job'] else
                            workflow(task['source'],self.root/'jobs',self.root/'translated',progress=report,mode='fast'))
            self.update(task['id'],status='done',job=result.get('job'),result=json.dumps(result,ensure_ascii=False))
            self.log(task,'Обработка завершена. '+json.dumps(result,ensure_ascii=False))
        except Exception as error:
            self.update(task['id'],status='error',error=str(error));self.log(task,'Ошибка: '+str(error))
        return True

    def log(self,task,message):
        with open(task['log'],'a',encoding='utf8') as log:log.write(now()+' · '+str(message)+'\n')

    def start(self):
        if self.thread and self.thread.is_alive():return
        self.recover()
        def work():
            while not self.stop.is_set():
                try:self.run_once()
                except Exception as error:
                    with open(self.data/'service-error.log','a',encoding='utf8') as log:log.write(now()+' '+str(error)+'\n')
                self.stop.wait(3)
        self.thread=threading.Thread(target=work,daemon=True);self.thread.start()
