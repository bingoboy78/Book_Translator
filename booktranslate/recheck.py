"""Review only warnings from a published book in a separate resumable job."""
from datetime import datetime
from contextlib import closing
from pathlib import Path
import hashlib
import json
import shutil
import sqlite3
import uuid
import time
from .store import Store,JobLock,now
from .workflow import ROOT,VERSION,SUPPORTED_VERSIONS,resume_workflow
from .integrity import verify_output
from .metrics import TimingSession


def locate_job(value):
    path=Path(value).resolve()
    if (path/'state.sqlite3').is_file():return path
    if not path.is_file():raise FileNotFoundError('Книга или задание не найдены: '+str(path))
    roots=dict.fromkeys((path.parent/'jobs',path.parent.parent/'jobs',ROOT/'jobs'))
    for root in roots:
        for job in sorted(root.glob('auto-*'),reverse=True):
            if not (job/'state.sqlite3').is_file():continue
            with Store.open(job) as s:
                w=s.meta('workflow')
                if not w:continue
                output=w.get('result',{}).get('output')
                if (output and Path(output).resolve()==path) or Path(s.meta('source')).resolve()==path:return job
    raise ValueError('Для этой книги не найдено автоматическое задание; выберите папку jobs\\auto-*')


def prepared_result(job):
    with Store.open(job) as s:
        w=s.meta('workflow')
        if w.get('phase')=='complete':return w['result']
        origin=s.meta('recheck_origin')
        return {'job':str(job),'state':'prepared','output':None,'review_units':len(origin['selected_units'])}


def prepare_recheck(parent,*,full=False):
    """SQLite backup includes WAL; staging directory is not discoverable as a job."""
    preparation_started=time.perf_counter()
    parent=Path(parent).resolve();root=parent.parent
    with JobLock(root),JobLock(parent/'workflow'),JobLock(parent),Store.open(parent) as s:
        s.validate();w=s.meta('workflow')
        if not w or w.get('version') not in SUPPORTED_VERSIONS or w.get('phase')!='complete':
            raise ValueError('Нужна завершённая автоматическая книга; незавершённую продолжите обычным запуском')
        # A changed reader bookmark is permissible; changed book text/resources aren't.
        verify_output(parent,w['result']['output'],allow_reader_metadata=True)
        records=s.db.execute('SELECT id,flags,issues,translations_hash FROM workflow_units ORDER BY id').fetchall()
        selected=[r['id'] for r in records if full or json.loads(r['flags']) or json.loads(r['issues'])]
        if not selected:return parent
        fingerprint=hashlib.sha256(json.dumps([full,[dict(r) for r in records]],sort_keys=True).encode()).hexdigest()
        origin_key='proofread_origin' if full else 'recheck_origin'
        for job in sorted(root.glob('auto-*'),reverse=True):
            if not (job/'state.sqlite3').is_file():continue
            with Store.open(job) as existing:
                origin=existing.meta(origin_key)
                if origin and origin['job']==str(parent) and origin['fingerprint']==fingerprint:return job
        token=uuid.uuid4().hex[:8]
        stage=root/('.recheck-'+token);stage.mkdir()
        snapshot=s.meta('snapshot')
        if snapshot not in ('source.epub','source.pdf'):raise ValueError('Unsupported source snapshot')
        shutil.copy2(parent/snapshot,stage/snapshot)
        if (parent/'assets').is_dir():shutil.copytree(parent/'assets',stage/'assets')
        with closing(sqlite3.connect(stage/'state.sqlite3')) as destination:s.db.backup(destination)
        with Store.open(stage) as child:
            with child.db:
                placeholders=','.join('?' for _ in selected)
                child.db.execute('UPDATE workflow_units SET review_pass=2')
                child.db.execute(f'UPDATE workflow_units SET review_pass=0 WHERE id IN ({placeholders})',selected)
                child.db.execute('DROP TABLE IF EXISTS workflow_recovery')
                child.db.execute('DROP TABLE IF EXISTS timing_stages')
                child.db.execute('DROP TABLE IF EXISTS timing_sessions')
                child.db.execute('DROP TABLE IF EXISTS final_checks')
                # Preserve all previous attempts/events; this is an explicitly new pass.
                new=dict(w,phase='prepared',final_only=bool(full))
                if full:new.update(final_review_enabled=True,final_only=True)
                for key in ('result','release','last_error'):new.pop(key,None)
                child.set_meta('workflow',new)
                child.db.execute('DELETE FROM metadata WHERE key=?',('recheck_origin' if full else 'proofread_origin',))
                child.set_meta('created',now())
                child.set_meta(origin_key,{'job':str(parent),'output':w['result']['output'],
                    'fingerprint':fingerprint,'selected_units':selected,'created':now()})
                child.db.execute('INSERT INTO workflow_events(unit_id,phase,created,accepted,data) VALUES(?,?,?,?,?)',
                    (None,'recheck_started',now(),1,json.dumps({'parent':str(parent),'selected_units':selected,'full_proofread':full})))
            child.validate()
        job=root/('auto-'+datetime.now().strftime('%Y%m%d-%H%M%S')+('-proofread-' if full else '-recheck-')+token)
        stage.rename(job)
        (job/'workflow').mkdir(exist_ok=True)
        with TimingSession(job,interval=0,started=preparation_started) as timing:timing.finish('complete')
        return job


def recheck_book(value,client=None,progress=None,prepare_only=False):
    parent=locate_job(value)
    with Store.open(parent) as s:origin=s.meta('recheck_origin')
    job=parent if origin else prepare_recheck(parent)
    if prepare_only:return prepared_result(job)
    return resume_workflow(job,client=client,progress=progress)
