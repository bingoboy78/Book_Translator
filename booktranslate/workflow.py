"""Resumable unattended local book translation. Existing jobs are never migrated silently."""
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
import json
import os
import re
import uuid
import hashlib
import time
from .model import Config, atomic_json, sha256
from .store import Store, JobLock, now
from .pipeline import prepare
from .quality import assess, relevant_terms, load_glossary,repeated_fragments,split_flags,numbers
from .translation import Ollama, select_installed_model, TranslationError
from .units import UnitModel, make_units, unexpected_markup, immutable_text, active_dropcap
from .urls import without_urls
from .epub import parse_xml,local
import zipfile
from .export import export_job, write_report
from .integrity import verify_output
from .recovery import HARD
from .metrics import TimingSession,timing_summary,volume_summary,summary_lines
from .documents import EXTRACTION_REVISION
from .paths import resource_root

VERSION=1
FAST_VERSION=2
SUPPORTED_VERSIONS=(VERSION,FAST_VERSION)
ROOT=Path(__file__).resolve().parent.parent


def texts_hash(texts):
    return hashlib.sha256(json.dumps(texts,ensure_ascii=False,sort_keys=True).encode('utf8')).hexdigest()


def check_source_coverage(doc):
    flags={f for p in doc.get('pages',[]) for f in p.get('flags',[])}|{f['code'] for f in doc.get('flags',[])}
    if flags&{'ocr_required','ocr_unavailable','extraction_text_mismatch'}:
        details=[]
        for code in ('ocr_required','ocr_unavailable','extraction_text_mismatch'):
            pages=[str(p['page']) for p in doc.get('pages',[]) if code in p.get('flags',[])]
            if pages:details.append(code+': страницы '+', '.join(pages[:15])+('…' if len(pages)>15 else ''))
        raise ValueError('Извлечение текста неполное (extraction/OCR): '+'; '.join(details)+'. Прогресс сохранён')


def preserve_illustrations(s):
    """Remove SVG slots from this NEW workflow job only; keep source XML untouched."""
    doc=s.meta('document')
    if doc['format']!='epub':return
    excluded=set();nodes=[]
    with zipfile.ZipFile(s.job/'source.epub') as z:
        trees={m:list(parse_xml(z.read(m)).iter()) for m in doc['members']}
        for n in doc['nodes']:
            el=trees[n['member']][n['index']]
            owner=el.getparent() if n['field']=='tail' else el
            inside=owner is not None and (local(owner)=='svg' or any(local(a)=='svg' for a in owner.iterancestors()))
            if n['member'].lower().endswith('.svg') or inside:excluded.update(n['ids'])
            else:nodes.append(n)
    if excluded:
        with s.db:
            s.db.executemany('DELETE FROM blocks WHERE id=?',[(bid,) for bid in excluded])
            doc['nodes']=nodes;s.set_meta('document',doc)
    if not s.rows():raise ValueError('Нет переводимого текста вне иллюстраций')


def flags_for(unit,texts,terms):
    source=' '.join(p['source'] for p in unit['parts'])
    target=' '.join(texts[p['id']] for p in unit['parts'])
    # Decorative dropcap halves are concatenated, not separated by a space.
    if active_dropcap(unit):
        first,second=unit['dropcap'];target=target.replace(texts[first]+' '+texts[second],texts[first]+texts[second],1)
    flags=assess(source,target,terms)
    if repeated_fragments(unit['parts'],texts):flags=sorted(set(flags+['repeated_fragment']))
    return flags


def check_candidate(unit,texts):
    ids=[p['id'] for p in unit['parts']]
    if not isinstance(texts,dict) or set(texts)!=set(ids):raise ValueError('Candidate ID coverage mismatch')
    sources={p['id']:p['source'] for p in unit['parts']}
    if any(not isinstance(t,str) or not t.strip() or unexpected_markup(sources[pid],t) for pid,t in texts.items()):
        raise ValueError('Empty candidate or markup rejected')
    for p in unit['parts']:
        if immutable_text(p['source']):
            if texts[p['id']]!=p['source']:raise ValueError('Immutable reference or URL changed')


def book_profile(s):
    rows=s.rows();headings=list(dict.fromkeys(r['meta'].get('section','') for r in rows if r['meta'].get('section')))
    words=re.findall(r'[a-z][a-z-]{3,}', ' '.join(r['source'] for r in rows).lower())
    stop=set('that this with from have were been their they your which would could should into when what there them then than these those about also will only some more other'.split())
    candidates=[{'source':w,'occurrences':n,'target':None,'status':'unconfirmed_source_candidate'} for w,n in Counter(words).most_common(160) if n>=3 and w not in stop][:40]
    profile={'title':s.meta('document')['title'],'sections':headings[:12],
             'domain':'product management, systems analysis, artificial intelligence and machine learning',
             'narrator':'Infer from source; keep consistent; do not invent author identity.',
             'term_candidates':candidates,'glossary_origin':'glossary.example.json snapshot; candidates not automatically approved'}
    return profile


def _cache_key(unit,terms):
    if unit.get('dropcap') or sum(len(p['source']) for p in unit['parts'])>160:
        return None
    if all(not re.search('[A-Za-z\u0590-\u05ff]',p['source']) or immutable_text(p['source']) for p in unit['parts']):
        return None
    return (tuple(p['source'] for p in unit['parts']),tuple((e['source'],e['target']) for e in terms))


def workflow(source,jobs_root=None,output_dir=None,client=None,progress=None,max_units=None,prepare_only=False,*,mode='full',stop_requested=None):
    if mode not in ('full','fast'):raise ValueError('Unsupported workflow mode: '+str(mode))
    target_version=FAST_VERSION if mode=='fast' else VERSION
    preparation_started=time.perf_counter()
    source=Path(source).resolve()
    if not source.is_file() or source.suffix.lower() not in ('.pdf','.epub'):raise ValueError('Нужна существующая книга PDF или EPUB')
    jobs_root=Path(jobs_root or ROOT/'jobs').resolve();jobs_root.mkdir(parents=True,exist_ok=True)
    output_dir=Path(output_dir or ROOT/'translated').resolve()
    digest=sha256(source)
    glossary=load_glossary(resource_root()/'glossary.example.json')
    # A root-level lock makes repeat drops race-free, including job preparation.
    with JobLock(jobs_root):
        for path in sorted(jobs_root.glob('auto-*')):
            if not (path/'state.sqlite3').is_file():continue
            with Store.open(path) as s:
                w=s.meta('workflow')
                compatible=w and w.get('version')==target_version and s.meta('source_hash')==digest and w['output_dir']==str(output_dir) and s.config.glossary==glossary
                if compatible and source.suffix.lower()=='.pdf' and (s.meta('extraction_revision') or 0)<EXTRACTION_REVISION:
                    blocked=any(set(p.get('flags',[]))&{'ocr_required','ocr_unavailable','extraction_text_mismatch'} for p in s.meta('document').get('pages',[]))
                    if blocked and not s.db.execute('SELECT 1 FROM blocks WHERE translation IS NOT NULL LIMIT 1').fetchone():
                        compatible=False  # Keep the failed preparation; rebuild safely in a NEW job.
            if compatible:
                job=path;break
        else:
            model=select_installed_model(Ollama(Config(timeout=10,retries=1)).models()) if client is None else getattr(client,'config',Config()).model
            config=Config(model=model,num_ctx=4096,num_predict=2048,glossary=glossary,ocr=source.suffix.lower()=='.pdf',
                          preserve_visual_blocks=source.suffix.lower()=='.pdf')
            job=jobs_root/('auto-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8])
            prepare(source,job,config)
            with Store.open(job) as s:
                preserve_illustrations(s)
                units=make_units(s)
                s.db.executescript('''CREATE TABLE workflow_units(id TEXT PRIMARY KEY,payload TEXT NOT NULL,translated INTEGER DEFAULT 0,review_pass INTEGER DEFAULT 0,flags TEXT DEFAULT '[]',issues TEXT DEFAULT '[]',translations_hash TEXT);
                    CREATE TABLE workflow_events(n INTEGER PRIMARY KEY,unit_id TEXT,phase TEXT,created TEXT,accepted INTEGER,data TEXT);''')
                with s.db:
                    for u in units:s.db.execute('INSERT INTO workflow_units(id,payload) VALUES(?,?)',(u['id'],json.dumps(u,ensure_ascii=False)))
                    s.set_meta('workflow',dict(version=target_version,mode=mode,output_dir=str(output_dir),phase='prepared',images='preserve_original',reviewer='local AI; not human approval',final_review_enabled=(target_version==VERSION)))
                    s.set_meta('book_profile',book_profile(s))
                    s.set_meta('workflow_asset_hashes',{str(p.relative_to(job)):sha256(p) for p in (job/'assets').glob('*') if p.is_file()})
            (job/'workflow').mkdir(exist_ok=True)
            with TimingSession(job,interval=0,started=preparation_started) as timing:
                timing.finish('complete')
    if prepare_only:
        with Store.open(job) as s:
            check_source_coverage(s.meta('document'))
            return {'job':str(job),'state':'prepared','output':None,'timing':timing_summary(job),'volume':volume_summary(s)}
    if stop_requested and stop_requested():
        with Store.open(job) as s:
            write_report(job)
            return {'job':str(job),'state':'paused','output':None,'timing':timing_summary(job),'volume':volume_summary(s)}
    return resume_workflow(job,client,progress,max_units,stop_requested=stop_requested)


def save_unit(s,unit,texts,flags,issues,phase,pass_number=0,generation_details=None,recovery=None,final_checkpoint=None):
    # All block changes and the checkpoint are committed together.
    with s.db:
        for p in unit['parts']:
            bid=p['id'];text=texts[bid]
            details={'workflow_version':VERSION,'unit':unit['id'],'phase':phase,'reviewer':'local AI; not human approval'}
            if generation_details:details['generation']=generation_details
            s.db.execute('UPDATE blocks SET translation=?,status=?,flags=?,updated=? WHERE id=?',
                (text,'needs_review' if flags or issues else 'done',json.dumps(flags+( ['model_uncertainty'] if issues else [])),now(),bid))
            s.db.execute('INSERT INTO attempts(block_id,created,translation,flags,details) VALUES(?,?,?,?,?)',
                (bid,now(),text,json.dumps(flags),json.dumps(details)))
        if unit.get('dropcap'):
            doc=s.meta('document');first,second=unit['dropcap']
            for n in doc['nodes']:
                if first in n.get('ids',[]):n['suffix']=''
                if second in n.get('ids',[]):n['prefix']=''
            s.set_meta('document',doc)
        s.db.execute('UPDATE workflow_units SET translated=1,review_pass=?,flags=?,issues=?,translations_hash=? WHERE id=?',
            (pass_number,json.dumps(flags),json.dumps(issues,ensure_ascii=False),texts_hash(texts),unit['id']))
        event(s,unit,phase,True,{'translations':texts,'flags':flags,'issues':issues,'generation':generation_details})
        if recovery:
            s.db.execute('UPDATE workflow_recovery SET attempts=?,state=?,last_error=NULL WHERE unit_id=?',
                         (*recovery,unit['id']))
        if final_checkpoint:
            s.db.execute('INSERT OR REPLACE INTO final_checks VALUES(?,?,?,?,?,?,?)',final_checkpoint)


def event(s,unit,phase,accepted,data):
    s.db.execute('INSERT INTO workflow_events(unit_id,phase,created,accepted,data) VALUES(?,?,?,?,?)',
        (unit['id'],phase,now(),int(accepted),json.dumps(data,ensure_ascii=False)))


def refresh_checks(s):
    """Re-evaluate cached heuristics after fixes without calling the model again."""
    rows={r['id']:r for r in s.rows()}
    with s.db:
        for record in s.db.execute('SELECT * FROM workflow_units').fetchall():
            if not record['translated']:continue
            unit=json.loads(record['payload']);texts={p['id']:rows[p['id']]['translation'] for p in unit['parts']}
            terms=relevant_terms(' '.join(p['source'] for p in unit['parts']),unit['context'],s.config.glossary)
            flags=flags_for(unit,texts,terms);issues=json.loads(record['issues'])
            if 'source_preserved_untranslated' in issues:flags=sorted(set(flags+['untranslated_source']))
            if flags!=json.loads(record['flags']):
                event(s,unit,'checks_refreshed',True,{'before':json.loads(record['flags']),'after':flags})
                s.db.execute('UPDATE workflow_units SET flags=? WHERE id=?',(json.dumps(flags),unit['id']))
            blockflags=flags+(['model_uncertainty'] if issues else [])
            for p in unit['parts']:
                s.db.execute('UPDATE blocks SET flags=?,status=? WHERE id=?',
                    (json.dumps(blockflags),'needs_review' if flags or issues else 'done',p['id']))


def repair_unit(s,record,client,profile,terms,progress,index,total,finish=False):
    """One missing-unit attempt, or finish its bounded recovery queue.

    Each accepted result and its repair checkpoint share a transaction. A crash
    never consumes an attempt without either its result or rejection history.
    """
    unit=json.loads(record['payload'])
    with s.db:s.db.execute('INSERT OR IGNORE INTO workflow_recovery(unit_id) VALUES(?)',(unit['id'],))
    queue=s.db.execute('SELECT * FROM workflow_recovery WHERE unit_id=?',(unit['id'],)).fetchone()
    start=queue['attempts']+1
    for attempt in range(start,3 if finish else min(3,start+1)):
        if progress:progress('repair',index,total,unit['location']+f' · попытка {attempt}/2')
        record=s.db.execute('SELECT * FROM workflow_units WHERE id=?',(unit['id'],)).fetchone()
        oldflags=json.loads(record['flags']);oldissues=json.loads(record['issues']);candidate=None
        try:
            candidate,issues=client.repair(unit,profile,terms,oldflags+oldissues,attempt=attempt)
            check_candidate(unit,candidate);flags=flags_for(unit,candidate,terms)
            if set(flags)&HARD:raise ValueError('Восстановление не сохранило защищённые значения')
            severe={'too_short','mostly_english','no_russian','repeated_sentence'}
            if record['translated'] and not set(oldflags)&HARD:
                if (len(set(flags)&severe),len(flags))>(len(set(oldflags)&severe),len(oldflags)):
                    raise ValueError('Восстановление ухудшает сохранённый перевод')
        except (ValueError,TranslationError) as error:
            with s.db:
                event(s,unit,'repair',False,{'attempt':attempt,'reason':str(error),'candidate':candidate,'details':getattr(error,'details',{})})
                s.db.execute('UPDATE workflow_recovery SET attempts=?,last_error=? WHERE unit_id=?',(attempt,str(error),unit['id']))
        else:
            if finish and record['review_pass']<2:
                # A unit recovered only at the final stage still receives an
                # editorial comparison. Finalize this checkpoint BEFORE staging.
                try:
                    edited,notes=client.review(unit,candidate,profile,terms)
                    check_candidate(unit,edited);editedflags=flags_for(unit,edited,terms)
                    if set(editedflags)&HARD or len(editedflags)>len(flags):
                        raise ValueError('Редактура восстановленного фрагмента добавляет замечания')
                except (ValueError,TranslationError) as error:
                    issues=sorted(set(issues+['repair_editorial_unavailable']))
                    with s.db:event(s,unit,'repair_review',False,{'reason':str(error),'details':getattr(error,'details',{})})
                else:
                    candidate,flags,issues=edited,editedflags,notes
            fast_mode=(s.meta('workflow') or {}).get('version')==FAST_VERSION
            blocking=bool(split_flags(flags)[0] or issues) if fast_mode else bool(flags or issues)
            state='finished' if finish and not blocking else 'queued'
            save_unit(s,unit,candidate,flags,issues,'repair',2 if finish else record['review_pass'],getattr(client,'last_details',None),recovery=(attempt,state))
            if not blocking:break
    if not finish:return
    record=s.db.execute('SELECT * FROM workflow_units WHERE id=?',(unit['id'],)).fetchone()
    flags=json.loads(record['flags']);issues=json.loads(record['issues'])
    queue=s.db.execute('SELECT * FROM workflow_recovery WHERE unit_id=?',(unit['id'],)).fetchone()
    if not record['translated'] or (set(flags)&HARD and not _keep_russian_over_source(s,unit,flags)):
        # Never publish known omissions/changed values as a successful Russian
        # translation. Preserve source explicitly; report it as untranslated.
        texts={p['id']:p['source'] for p in unit['parts']}
        if unit.get('dropcap'):
            second=unit['dropcap'][1];texts[second]=unit.get('dropcap_gap','')+texts[second]
        save_unit(s,unit,texts,['untranslated_source'],['source_preserved_untranslated'],
                  'source_fallback',2,{'last_error':queue['last_error']},recovery=(queue['attempts'],'exhausted'))
        if progress:progress('untranslated',index,total,unit['location'])
    else:
        fast_mode=(s.meta('workflow') or {}).get('version')==FAST_VERSION
        blocking=bool(split_flags(flags)[0] or issues) if fast_mode else bool(flags or issues)
        with s.db:s.db.execute('UPDATE workflow_recovery SET state=? WHERE unit_id=?',
                               ('exhausted' if blocking else 'finished',unit['id']))


def _stop_flag(lockdir,stop_requested):
    return bool((stop_requested and stop_requested()) or (lockdir/'stop.request').is_file())


def resume_workflow(job,client=None,progress=None,max_units=None,*,stop_requested=None):
    job=Path(job).resolve()
    if max_units is not None and max_units<1:raise ValueError('max_units must be positive')
    lockdir=job/'workflow'
    if not lockdir.is_dir():
        with Store.open(job) as s:
            if not s.meta('workflow'):raise ValueError('Это не автоматическое задание; старые задания продолжайте командой run')
        lockdir.mkdir(exist_ok=True)
    with JobLock(lockdir):
        try:
            with JobLock(job),Store.open(job) as s,TimingSession(job,enabled=s.meta('workflow').get('phase')!='complete') as timing:
                s.validate();w=s.meta('workflow')
                if w.pop('cancelled',None):
                    with s.db:s.set_meta('workflow',w)
                check_source_coverage(s.meta('document'))
                if w['version'] not in SUPPORTED_VERSIONS:raise ValueError('Unsupported workflow version')
                fast_mode=(w['version']==FAST_VERSION)
                # Additive queue for existing version-1 checkpoints; no source or
                # translation migration, and no change to completed releases.
                s.db.execute('''CREATE TABLE IF NOT EXISTS workflow_recovery(
                    unit_id TEXT PRIMARY KEY,attempts INTEGER DEFAULT 0,state TEXT DEFAULT 'queued',last_error TEXT)''')
                s.db.commit()
                rowmap={r['id']:r for r in s.rows()}
                for record in s.db.execute('SELECT * FROM workflow_units'):
                    u=json.loads(record['payload'])
                    if any(rowmap[p['id']]['source']!=p['source'] for p in u['parts']):raise ValueError('Unit source changed')
                    if record['translated'] and texts_hash({p['id']:rowmap[p['id']]['translation'] for p in u['parts']})!=record['translations_hash']:
                        raise ValueError('Перевод изменён вне автоматического процесса; контрольные точки недействительны')
                atomic_json(job/'book-profile.json',s.meta('book_profile'))
                atomic_json(job/'glossary-used.json',s.config.glossary)
                if progress:progress('prepare',0,s.db.execute('SELECT count(*) FROM workflow_units').fetchone()[0],str(job))
                if client is None:
                    from .urls import url_ranges_for_store
                    client=UnitModel(s.config,url_ranges=url_ranges_for_store(s))
                digest=client.identity(s.config.model)
                if s.meta('model_digest') not in (None,digest):raise ValueError('Installed model changed; нельзя смешивать версии модели')
                with s.db:s.set_meta('model_digest',digest)
                if w.get('phase')=='complete':
                    result=w['result']
                    if sha256(result['output'])!=result['verification']['sha256']:
                        # Calibre writes reading positions into an EPUB. Recheck the whole
                        # book instead of trusting a changed hash or re-translating it.
                        checked=verify_output(job,result['output'],allow_reader_metadata=True)
                        result['verification']=checked
                        w['result']=result
                        with s.db:s.set_meta('workflow',w)
                    result['timing']=timing_summary(job)
                    result['volume']=volume_summary(s,result['verification'])
                    with s.db:s.set_meta('workflow',dict(w,result=result))
                    write_report(job)
                    atomic_json(job/'workflow-result.json',result)
                    write_workflow_report(job,result)
                    return result
                profile=s.meta('book_profile');brief={k:v for k,v in profile.items() if k not in ('term_candidates','sections')}
                brief['sections']=profile['sections'][:5]
                completed=0
                translation_cache={}
                if fast_mode:
                    for rec in s.db.execute('SELECT payload,translated,flags,issues FROM workflow_units WHERE translated=1 ORDER BY id'):
                        if json.loads(rec['issues']):continue
                        rec_flags=json.loads(rec['flags'])
                        if split_flags(rec_flags)[0]:continue
                        u=json.loads(rec['payload'])
                        u_terms=relevant_terms(' '.join(p['source'] for p in u['parts']),u['context'],s.config.glossary)
                        key=_cache_key(u,u_terms)
                        if key and key not in translation_cache:
                            translation_cache[key]=([rowmap[p['id']]['translation'] for p in u['parts']],rec_flags)
                if w.get('final_only') or w.get('phase')=='proofread':
                    return finish_final(job,s,client,brief,progress,timing,max_units,stop_requested=stop_requested,lockdir=lockdir)
                for phase in ('translate','review'):
                    w['phase']=phase
                    with s.db:s.set_meta('workflow',w)
                    records=s.db.execute('SELECT * FROM workflow_units ORDER BY id').fetchall()
                    if phase=='review' and s.meta('recheck_origin'):
                        records=[r for r in records if r['review_pass']<2]
                    if phase=='translate' and all(r['translated'] or s.db.execute('SELECT 1 FROM workflow_recovery WHERE unit_id=?',(r['id'],)).fetchone() for r in records):continue
                    if phase=='review' and all(r['review_pass']>=2 for r in records):continue
                    timing.switch(phase)
                    total=len(records)
                    for index,record in enumerate(records,1):
                        if phase=='translate' and record['translated']:continue
                        if phase=='translate' and s.db.execute('SELECT 1 FROM workflow_recovery WHERE unit_id=?',(record['id'],)).fetchone():continue
                        if phase=='review' and record['review_pass']>=2:continue
                        if (max_units is not None and completed>=max_units) or _stop_flag(lockdir,stop_requested):
                            (lockdir/'stop.request').unlink(missing_ok=True)
                            timing.finish('paused')
                            write_report(job);return {'job':str(job),'state':'paused','output':None,'timing':timing_summary(job),'volume':volume_summary(s)}
                        unit=json.loads(record['payload'])
                        if progress:progress(phase,index,total,unit['location'])
                        terms=relevant_terms(' '.join(p['source'] for p in unit['parts']),unit['context'],s.config.glossary)
                        if phase=='translate':
                            # Literals never need an inference call.
                            try:
                                cache_hit=False
                                if all(not re.search('[A-Za-z\u0590-\u05ff]',p['source']) or re.fullmatch(r'https?://\S+',p['source']) for p in unit['parts']):
                                    texts={p['id']:p['source'] for p in unit['parts']};issues=[]
                                else:
                                    key=_cache_key(unit,terms) if fast_mode else None
                                    if key and key in translation_cache:
                                        cached_texts,_=translation_cache[key]
                                        texts={p['id']:t for p,t in zip(unit['parts'],cached_texts)}
                                        issues=[];cache_hit=True
                                    else:
                                        texts,issues=client.translate(unit,brief,terms)
                                check_candidate(unit,texts)
                                flags=flags_for(unit,texts,terms)
                            except (ValueError,TranslationError) as error:
                                with s.db:
                                    event(s,unit,'translate',False,{'reason':str(error),'details':getattr(error,'details',{})})
                                    s.db.execute('INSERT OR IGNORE INTO workflow_recovery(unit_id,last_error) VALUES(?,?)',(unit['id'],str(error)))
                                if progress:progress('deferred',index,total,unit['location'])
                            else:
                                critical_flags,_=split_flags(flags)
                                pass_done=2 if (fast_mode and not critical_flags and not issues) else 0
                                gen_details={'cached_duplicate':True} if cache_hit else getattr(client,'last_details',None)
                                save_unit(s,unit,texts,flags,issues,'translate',pass_number=pass_done,generation_details=gen_details)
                                if fast_mode and not critical_flags and not issues:
                                    key=_cache_key(unit,terms)
                                    if key and key not in translation_cache:
                                        translation_cache[key]=([texts[p['id']] for p in unit['parts']],flags)
                        else:
                            # Missing translations are repaired AFTER the entire
                            # first pass; failed repair cannot block other units.
                            if not record['translated']:
                                with timing.section('repair'):
                                    repair_unit(s,record,client,brief,terms,progress,index,total)
                                record=s.db.execute('SELECT * FROM workflow_units WHERE id=?',(unit['id'],)).fetchone()
                                if not record['translated']:
                                    completed+=1
                                    timing.checkpoint()
                                    continue
                            rowmap=s.rows_for([p['id'] for p in unit['parts']])
                            texts={p['id']:rowmap[p['id']]['translation'] for p in unit['parts']}
                            oldflags=json.loads(record['flags']);oldissues=json.loads(record['issues'])
                            start=record['review_pass']+1
                            for passno in range(start,3):
                                candidate=None
                                try:
                                    if 'untranslated_source' in oldflags or 'source_preserved_untranslated' in oldissues:
                                        candidate,issues=client.translate(unit,brief,terms)
                                    else:
                                        candidate,issues=client.review(unit,texts,brief,terms)
                                    check_candidate(unit,candidate);flags=flags_for(unit,candidate,terms)
                                    if not (set(flags)&HARD).issubset(set(oldflags)&HARD) or len(flags)>len(oldflags):
                                        raise ValueError('Исправление добавляет новые замечания')
                                except (ValueError,TranslationError) as e:
                                    with s.db:
                                        event(s,unit,'review',False,{'pass':passno,'reason':str(e),'candidate':candidate,'details':getattr(e,'details',{})})
                                        s.db.execute('UPDATE workflow_units SET review_pass=?,issues=? WHERE id=?',(passno,json.dumps(oldissues+['rejected_correction']),unit['id']))
                                        for p in unit['parts']:
                                            row=s.db.execute('SELECT flags FROM blocks WHERE id=?',(p['id'],)).fetchone()
                                            blockflags=sorted(set(json.loads(row['flags'])+['rejected_correction']))
                                            s.db.execute("UPDATE blocks SET status='needs_review',flags=? WHERE id=?",(json.dumps(blockflags),p['id']))
                                    oldissues=oldissues+['rejected_correction']
                                    continue
                                save_unit(s,unit,candidate,flags,issues,'review',passno,getattr(client,'last_details',None))
                                texts,oldflags,oldissues=candidate,flags,issues
                                done_check=(not split_flags(flags)[0]) if fast_mode else (not flags)
                                if done_check and not issues:
                                    with s.db:s.db.execute('UPDATE workflow_units SET review_pass=2 WHERE id=?',(unit['id'],))
                                    break
                        completed+=1
                        timing.checkpoint()
                refresh_checks(s)
                timing.switch('repair')
                w['phase']='repair'
                with s.db:s.set_meta('workflow',w)
                records=s.db.execute('SELECT * FROM workflow_units ORDER BY id').fetchall()
                if fast_mode:
                    pending=[r for r in records if not r['translated'] or split_flags(json.loads(r['flags']))[0] or json.loads(r['issues'])]
                else:
                    pending=[r for r in records if not r['translated'] or json.loads(r['flags']) or json.loads(r['issues'])]
                for index,record in enumerate(pending,1):
                    checkpoint=s.db.execute('SELECT state FROM workflow_recovery WHERE unit_id=?',(record['id'],)).fetchone()
                    if checkpoint and checkpoint['state'] in ('finished','exhausted'):continue
                    if (max_units is not None and completed>=max_units) or _stop_flag(lockdir,stop_requested):
                        (lockdir/'stop.request').unlink(missing_ok=True)
                        timing.finish('paused')
                        write_report(job);return {'job':str(job),'state':'paused','output':None,'timing':timing_summary(job),'volume':volume_summary(s)}
                    unit=json.loads(record['payload'])
                    terms=relevant_terms(' '.join(p['source'] for p in unit['parts']),unit['context'],s.config.glossary)
                    repair_unit(s,record,client,brief,terms,progress,index,len(pending),finish=True)
                    completed+=1
                    timing.checkpoint()
                refresh_checks(s)
                return finish_final(job,s,client,brief,progress,timing,None if max_units is None else max_units-completed,stop_requested=stop_requested,lockdir=lockdir)
        except BaseException as exc:
            with Store.open(job) as s:
                w=s.meta('workflow')
                if w:
                    w['last_error']=str(exc) or type(exc).__name__
                    with s.db:s.set_meta('workflow',w)
            try:write_report(job)
            except Exception:pass
            raise


def _keep_russian_over_source(s,unit,flags):
    """Avoid discarding a valid Russian translation for non-loss numeric discrepancies."""
    if not set(flags)&HARD:return False
    if set(flags)-{'numbers_changed','too_short','too_long','glossary_omitted_on_plain_recovery'} - {f for f in flags if f.startswith('glossary:')}:
        return False
    rows=s.rows_for([p['id'] for p in unit['parts']])
    src=' '.join(without_urls(p['source']) for p in unit['parts'])
    tr=' '.join(without_urls(rows[p['id']]['translation'] or '') for p in unit['parts'])
    if not re.search(r'[А-Яа-яЁё]',tr):return False
    en=numbers(src,'en');ru=numbers(tr,'ru')
    if not (en-ru):return True
    from decimal import Decimal
    covered=set(ru)
    for m in re.finditer(r'\b(1[0-1]|[1-9])(?::([0-5]\d))?\s*p\.?\s*m\.?(?!\w)',src,re.I):
        h=int(m.group(1))
        if (Decimal(h+12),'') in ru:covered.add((Decimal(h),''))
    for m in re.finditer(r"(?<!\w)[’'](\d{2})\b",src):
        yy=int(m.group(1))
        if (Decimal(1900+yy),'') in ru or (Decimal(2000+yy),'') in ru:covered.add((Decimal(yy),''))
    for m in re.finditer(r'(?<!\w)[$€£¥₪]?\s*(\d+(?:\.\d+)?)\s*([KkMm])\b',src):
        base=Decimal(m.group(1));mul=1000 if m.group(2).lower()=='k' else 1000000
        if (base*mul,'') in ru:covered.add((base,''))
    if re.search(r'\b1\s*:\s*1s?\b',src,re.I) and re.search(r'(?i)(?:индивидуальн|личн\w+\s+встреч|тет-а-тет|один\s+на\s+один)',tr):
        covered.add((Decimal(1),''))
    return all(k in covered for k in en)


def finish_final(job,s,client,brief,progress,timing,limit,*,stop_requested=None,lockdir=None):
    w=s.meta('workflow')
    full_final=bool(w.get('final_review_enabled'))
    trouble_ids=None
    if not full_final:
        trouble_ids={r['id'] for r in s.db.execute('SELECT id,translated,flags FROM workflow_units')
                     if not r['translated'] or set(json.loads(r['flags']))&(HARD|{'untranslated_source'})}
    if full_final or trouble_ids:
        from .proofread import run_final_review,write_proofread_report
        w['phase']='proofread'
        with s.db:s.set_meta('workflow',w)
        timing.switch('proofread')
        check_stop=(lambda:_stop_flag(lockdir,stop_requested)) if lockdir else stop_requested
        done=run_final_review(s,client,brief,progress,timing,limit,only_units=trouble_ids,stop_requested=check_stop)
        write_proofread_report(job)
        if not done:
            if lockdir:(lockdir/'stop.request').unlink(missing_ok=True)
            timing.finish('paused');write_report(job)
            return {'job':str(job),'state':'paused','output':None,'timing':timing_summary(job),'volume':volume_summary(s)}
        refresh_checks(s)
    if _stop_flag(lockdir,stop_requested) if lockdir else (stop_requested and stop_requested()):
        if lockdir:(lockdir/'stop.request').unlink(missing_ok=True)
        timing.finish('paused');write_report(job)
        return {'job':str(job),'state':'paused','output':None,'timing':timing_summary(job),'volume':volume_summary(s)}
    timing.switch('verify')
    return publish(job,progress,locked=True,timing=timing)


def publish(job,progress=None,locked=False,timing=None):
    with Store.open(job) as s:
        w=s.meta('workflow');doc=s.meta('document')
        check_source_coverage(doc)
        if doc.get('partial'):raise ValueError('Пробный фрагмент не является полной книгой')
        if any(r['status'] in ('pending','error') for r in s.rows()):raise ValueError('Есть непереведённые блоки')
        # Required OCR is missing source content, not a cosmetic warning.
        docflags=[f for p in doc.get('pages',[]) for f in p.get('flags',[])]+[f['code'] for f in doc.get('flags',[])]
        if set(docflags)&{'ocr_required','ocr_unavailable'}:raise ValueError('В исходнике есть нераспознанные страницы: нужен OCR')
        residual=[dict(r) for r in s.db.execute("SELECT id,flags,issues FROM workflow_units WHERE flags!='[]' OR issues!='[]'")]
        untranslated=[r['id'] for r in residual if 'untranslated_source' in json.loads(r['flags'])]
        actionable=[f for f in docflags if f not in ('figure_labels_review','blank_page')]
        needs_review=bool(residual or actionable)
        release=w.get('release')
        if release is None:
            directory=Path(w['output_dir']);directory.mkdir(parents=True,exist_ok=True)
            stem=Path(s.meta('source')).stem[:100]
            tag='_RU_incomplete_' if untranslated else '_RU_requires_review_' if needs_review else '_RU_'
            destination=directory/(stem+tag+job.name+'.'+doc['format'])
            stage=directory/('.'+job.name+'.stage.'+doc['format'])
            release={'destination':str(destination),'stage':str(stage)}
            w['release']=release
            with s.db:s.set_meta('workflow',w)
        source_hash=s.meta('source_hash')
    if progress:progress('verify',0,1,str(job))
    destination=Path(release['destination']);stage=Path(release['stage'])
    if destination.exists():
        if not release.get('sha256') or sha256(destination)!=release['sha256']:raise FileExistsError('Не перезаписываем существующий результат: '+str(destination))
        verification=verify_output(job,destination)
    else:
        if not stage.exists():export_job(job,stage,allow_review=True,_lock_held=locked)
        verification=verify_output(job,stage)
        release['sha256']=verification['sha256']
        with Store.open(job) as s:
            w=s.meta('workflow');w['release']=release
            with s.db:s.set_meta('workflow',w)
        # Windows rename is atomic and refuses to replace an existing destination.
        if os.name=='nt':os.rename(stage,destination)
        else:
            os.link(stage,destination)
            stage.unlink()
    result={'job':str(job),'state':'requires_review' if needs_review else 'complete',
            'output':str(destination),'review_units':len(residual),'document_issues':actionable,
            'untranslated_units':len(untranslated),'untranslated_unit_ids':untranslated,
            'original_illustrations_preserved':doc['format']=='epub' or not verification.get('omitted_page_snapshots',0),
            'source_page_snapshots_in_book':False if verification.get('layout_version')==2 else None,
            'verification':verification,'source_hash':source_hash}
    from .proofread import write_proofread_report
    result['final_review']=write_proofread_report(job)
    if timing:timing.finish('complete')
    result['timing']=timing_summary(job)
    with Store.open(job) as s:
        result['volume']=volume_summary(s,verification)
        w=s.meta('workflow');w.update(phase='complete',result=result)
        w.pop('last_error',None)
        with s.db:s.set_meta('workflow',w)
    atomic_json(job/'workflow-result.json',result)
    write_report(job)
    write_workflow_report(job,result)
    return result


def write_workflow_report(job,result):
    with Store.open(job) as s:
        events=[dict(r) for r in s.db.execute('SELECT * FROM workflow_events ORDER BY n')]
        atomic_json(job/'editorial-history.json',events)
        warnings=[dict(r) for r in s.db.execute("SELECT id,flags,issues FROM workflow_units WHERE flags!='[]' OR issues!='[]'")]
    untranslated=result.get('untranslated_units',0)
    title=('Сборка завершена; есть непереведённые фрагменты' if untranslated else
           'Готово, есть места для проверки' if result['state']=='requires_review' else 'Сборка и автоматические проверки завершены')
    fallback=('<p><strong>Сохранены исходные фрагменты: '+str(untranslated)+'. После двух попыток восстановления модель не дала допустимого перевода. Они перечислены ниже как untranslated_source. Это не полностью переведённая книга.</strong></p>' if untranslated else '')
    html='<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Результат перевода</title><style>body{font:18px/1.6 system-ui;max-width:1000px;margin:auto;padding:24px}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style><h1>'+title+'</h1><p><a href="'+escape(Path(result['output']).as_uri(),quote=True)+'">Открыть книгу</a></p><p>Иллюстрации и надписи в них сохранены в оригинале. Проверка ИИ не заменяет полную человеческую вычитку.</p><p><a href="review.html">Оригинал и перевод всех блоков</a> · <a href="editorial-history.json">История перевода и исправлений</a> · <a href="book-profile.json">Профиль книги</a> · <a href="glossary-used.json">Применённый глоссарий</a></p><h2>Оставшиеся сомнения</h2><pre>'+escape(json.dumps(warnings,ensure_ascii=False,indent=2))+'</pre><h2>Проверки сборки</h2><pre>'+escape(json.dumps(result['verification'],ensure_ascii=False,indent=2))+'</pre></html>'
    html=html.replace('<h2>Оставшиеся сомнения</h2>',fallback+'<h2>Оставшиеся сомнения</h2>')
    if result['verification'].get('layout_version')==2:
        html=html.replace('Иллюстрации и надписи в них сохранены в оригинале.',
                          'Снимки исходных страниц оставлены в отчёте и не включены в книгу. Отдельные извлечённые иллюстрации сохраняют оригинальные надписи.')
    html=html.replace('<h2>Оставшиеся сомнения</h2>','<p><a href="proofread-report.html">Открыть понятный список замечаний: оригинал и перевод рядом</a></p><h2>Оставшиеся сомнения</h2>')
    summary='<section><h2>Время и объём обработки</h2>'+''.join('<p>'+escape(line)+'</p>' for line in summary_lines(result)[1:])+'</section>'
    html=html.replace('<h2>Оставшиеся сомнения</h2>',summary+'<h2>Оставшиеся сомнения</h2>')
    (job/'workflow-report.html').write_text(html,encoding='utf8')
