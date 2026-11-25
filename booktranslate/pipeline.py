from collections import Counter
from pathlib import Path
import re
import shutil
import uuid
from .documents import extract,EXTRACTION_REVISION
from .model import Config, sha256
from .quality import assess, relevant_terms
from .store import Store, JobLock
from .translation import Ollama, GenerationLimitError
from .urls import URLProtection,url_ranges_for_store


def prepare(source,job,config=None,pages=None):
    config=config or Config();source=Path(source).resolve();job=Path(job).resolve()
    if not source.is_file(): raise FileNotFoundError(source)
    if source.suffix.lower() not in ('.pdf','.epub'): raise ValueError('Expected a PDF or EPUB')
    if job.exists(): raise FileExistsError('Job directory already exists; choose resume or another directory')
    job.parent.mkdir(parents=True,exist_ok=True)
    stage=job.parent/('.preparing-'+uuid.uuid4().hex)
    stage.mkdir()
    try:
        original_hash=sha256(source)
        snapshot=stage/('source'+source.suffix.lower())
        shutil.copyfile(source,snapshot)
        document,blocks=extract(snapshot,stage,config,pages)
        document['title']=source.stem
        if sha256(source)!=original_hash or sha256(snapshot)!=original_hash:
            raise ValueError('Source changed while preparing')
        with Store.create(stage,source,config,document,blocks) as s:
            with s.db:
                s.set_meta('snapshot',snapshot.name)
                s.set_meta('extraction_revision',EXTRACTION_REVISION)
        stage.rename(job)
    except BaseException:
        # Only this invocation's freshly-created staging folder is removed.
        shutil.rmtree(stage)
        raise
    return status(job)


def run_job(job,client=None,limit=None,retry_review=False,progress=None):
    if limit is not None and limit<1: raise ValueError('limit must be positive')
    with JobLock(job),Store.open(job) as s:
        s.validate();config=s.config;client=client or Ollama(config)
        digest=client.identity(config.model)
        if s.meta('model_digest') not in (None,digest):
            raise ValueError('Installed model changed; prepare a new job to avoid mixing versions')
        with s.db: s.set_meta('model_digest',digest)
        completed=0;previous='';url_ranges=url_ranges_for_store(s)
        for row in s.rows():
            todo=row['status'] in ('pending','error') or (retry_review and row['status']=='needs_review')
            if not todo:
                if row['translation']: previous=row['translation'][-350:]
                continue
            if limit is not None and completed>=limit: break
            context=row['meta'].get('section','')+'\n'+row['meta'].get('context','')[:600]+'\nPrevious Russian: '+previous
            terms=relevant_terms(row['source'],context,config.glossary)
            if len(row['source'])<80: context=''
            try:
                if progress:progress(row['id'],row['location'],'translating')
                # Numeric markers and standalone URLs are immutable, not model tasks.
                if not re.search(r'[A-Za-z\u0590-\u05ff]',row['source']) or re.fullmatch(r'https?://\S+',row['source'],re.I):
                    result=row['source'];details={'preserved_literal':True}
                    flags=[]
                else:
                    shield=URLProtection(row['source'],url_ranges.get(row['id'],()))
                    result,details=client.translate(shield.masked,context,terms)
                    result=shield.restore(result)
                    flags=assess(row['source'],result,terms)
                    if details.get('context_and_glossary_omitted_on_retry') and terms:
                        flags.append('glossary_retry_review')
                s.save_result(row['id'],result,flags,details)
                previous=result[-350:];completed+=1
                if progress:progress(row['id'],row['location'],'needs_review' if flags else 'done')
            except Exception as e:
                # Do not replace an existing candidate when a retry failed.
                if row['translation']:
                    with s.db:
                        s.db.execute('INSERT INTO attempts(block_id,created,translation,flags,details) VALUES(?,datetime("now"),?,?,?)',
                                     (row['id'],row['translation'],'[]','{"retry_failed":true}'))
                else:s.save_result(row['id'],'',['generation_error'],{'error':str(e),**getattr(e,'details',{})},status='error')
                if isinstance(e,GenerationLimitError):
                    completed+=1
                    if progress:progress(row['id'],row['location'],'generation_failed')
                    continue
                raise
    return status(job)


def status(job):
    with Store.open(job) as s:
        rows=s.rows();counts=Counter(r['status'] for r in rows);doc=s.meta('document')
        warnings=[{'location':f"p{p['page']}",'code':f} for p in doc.get('pages',[]) for f in p.get('flags',[]) if f!='blank_page']+doc.get('flags',[])
        pending=counts['pending']+counts['error']
        state='incomplete' if pending else ('needs_review' if counts['needs_review'] or warnings else 'checks_passed')
        if doc.get('partial'):state='sample_'+state
        return {'job':str(s.job),'source':s.meta('source'),'model':s.config.model,
                'state':state,'total':len(rows),'pending':pending,'done':counts['done'],
                'approved':counts['approved'],'needs_review':counts['needs_review'],
                'errors':counts['error'],'document_warnings':warnings,'partial':doc.get('partial',False)}
