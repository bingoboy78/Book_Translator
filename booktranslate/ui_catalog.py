"""Read-only views of old and current jobs; never migrate book state for the UI."""
from contextlib import closing
from pathlib import Path
import json,re,sqlite3
from .store import JobLock
from .metrics import timing_summary

PHASES={'prepare':('Подготовка',1),'prepared':('Подготовка',1),'translate':('Перевод',2),
        'review':('Проверка и исправления',3),'repair':('Восстановление',4),
        'proofread':('Финальная вычитка',5),'verify':('Сборка и проверка',6),'complete':('Завершено',6),'queued':('Ожидание очереди',0)}


def scoped_job(root,job):
    root=Path(root).resolve();job=Path(job).resolve()
    if job.parent!=root/'jobs' or not re.fullmatch(r'auto-[A-Za-z0-9-]+',job.name) or not (job/'state.sqlite3').is_file():
        raise ValueError('Задание не найдено в папке переводчика')
    return job


def lock_held(folder):
    folder=Path(folder)
    if not (folder/'run.lock').is_file():return False
    try:
        with JobLock(folder):return False
    except RuntimeError:return True


def job_dirs(root):
    return [p for p in (Path(root)/'jobs').glob('auto-*') if p.is_dir() and (p/'state.sqlite3').is_file() and p.resolve().parent==Path(root).resolve()/'jobs']


def external_busy(root):
    if lock_held(Path(root)/'jobs'):return True
    return any(lock_held(p/'workflow') or lock_held(p) or lock_held(p/'completion-queue') for p in job_dirs(root))


def job_view(root,job):
    job=scoped_job(root,job)
    with closing(sqlite3.connect((job/'state.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=.5)) as db:
        db.row_factory=sqlite3.Row
        meta={r['key']:json.loads(r['value']) for r in db.execute('select * from metadata')}
        w=meta.get('workflow')
        if not w:return None
        tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        phase=w.get('phase','prepare');result=w.get('result') or {}
        active=lock_held(job/'workflow') or lock_held(job)
        waiting=lock_held(job/'completion-queue') and not active
        if phase=='complete':status='incomplete' if result.get('untranslated_units') else 'warning' if result.get('state')=='requires_review' else 'complete'
        elif active:status='running'
        elif waiting:status='queued'
        elif w.get('cancelled'):status='cancelled'
        elif w.get('last_error'):status='error'
        else:status='paused'
        units=db.execute('select count(*) from workflow_units').fetchone()[0] if 'workflow_units' in tables else 0
        done=0;total=units
        if phase=='translate':done=db.execute('select count(*) from workflow_units where translated=1').fetchone()[0]
        elif phase=='review':done=db.execute('select count(*) from workflow_units where review_pass>=2').fetchone()[0]
        elif phase=='repair' and 'workflow_recovery' in tables:
            queue={r['unit_id']:r['state'] for r in db.execute('select unit_id,state from workflow_recovery')}
            pending={r['id'] for r in db.execute("select id from workflow_units where translated=0 or flags!='[]' or issues!='[]'")}
            total=len(set(queue)|pending);done=sum(v in ('finished','exhausted') for v in queue.values())
        elif phase=='proofread' and 'final_checks' in tables:done=db.execute("select count(*) from final_checks where state in ('done','warning')").fetchone()[0]
        elif phase in ('complete','verify'):done=1 if phase=='complete' else 0;total=1
        output=result.get('output');exists=bool(output and Path(output).is_file())
        blocks=db.execute('select count(*) from blocks').fetchone()[0]
        chars=db.execute('select coalesce(sum(length(source)),0) from blocks').fetchone()[0]
        document=meta.get('document',{});format=document.get('format','')
        volume=result.get('volume') or {'format':format,'source_pages':document.get('source_pages'),'total_blocks':blocks,
            'estimated_text_pages':(chars+1799)//1800,'source_characters':chars}
        error=w.get('last_error')
        if phase=='complete' and not exists:status='error';error='Готовый файл не найден. Возможно, его переместили.'
        return {'id':job.name,'job':str(job),'source':meta.get('source',''),'source_hash':meta.get('source_hash'),
            'name':Path(meta.get('source','Книга')).stem.replace('_',' '),'created':meta.get('created',''),
            'status':status,'phase':phase,'stage':PHASES.get(phase,(phase,0))[0],'step':PHASES.get(phase,('',0))[1],
            'done':done,'total':total,'percent':min(100,round(done*100/total)) if total else None,
            'error':error,'output':output if exists else None,'review_units':result.get('review_units',0),
            'untranslated_units':result.get('untranslated_units',0),'volume':volume,'timing':result.get('timing') or timing_summary(job),
            'model':meta.get('config',{}).get('model',''),'glossary_terms':len(meta.get('config',{}).get('glossary',[])),
            'reports':{n:(job/n).is_file() for n in ('workflow-report.html','proofread-report.html','review.html')}}


def catalog(root,*,grouped=True):
    views=[]
    for job in job_dirs(root):
        try:
            view=job_view(root,job)
            if view:views.append(view)
        except (OSError,ValueError,sqlite3.Error,KeyError):continue
    views.sort(key=lambda v:v['created'],reverse=True)
    if not grouped:return views
    books={};priority={'running':3,'queued':2}
    for view in views:
        key=view['source_hash'] or view['source']
        if key not in books or priority.get(view['status'],0)>priority.get(books[key]['status'],0):books[key]=view
    return sorted(books.values(),key=lambda v:({'running':2,'queued':1}.get(v['status'],0),v['created']),reverse=True)
