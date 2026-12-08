"""Bounded final editing, after native recovery; independent resumable checkpoints."""
from html import escape
from pathlib import Path
import json
from .store import Store,now
from .quality import relevant_terms,assess
from .translation import TranslationError
from .recovery import HARD


def setup(s):
    s.db.execute('''CREATE TABLE IF NOT EXISTS final_checks(
        unit_id TEXT PRIMARY KEY,input_hash TEXT,output_hash TEXT,attempts INTEGER,
        state TEXT,changed INTEGER,issues TEXT)''')
    s.db.commit()


def check_final_candidate(unit,texts,terms,oldflags):
    from .workflow import check_candidate,flags_for
    from .units import model_parts,active_dropcap
    check_candidate(unit,texts)
    flags=flags_for(unit,texts,terms)
    rescue_untranslated='untranslated_source' in oldflags and not (set(flags)&{'empty','links_changed','reference_markers_changed','editor_comment','no_russian','mostly_english','repeated_sentence'})
    hard_check=HARD-({'numbers_changed'} if rescue_untranslated else set())
    for part in model_parts(unit):
        text=texts[part['id']]
        if active_dropcap(unit) and part['id']==unit['dropcap'][0]:text+=texts[unit['dropcap'][1]]
        if set(assess(part['source'],text))&hard_check:raise ValueError('Нарушены числа, ссылки или содержание слота: '+part['id'])
    risk={'too_short','too_long','mostly_english','no_russian','repeated_fragment'}
    allowed_risk=set(risk) if 'untranslated_source' in oldflags else (set(oldflags)&risk)
    if set(flags)&hard_check or (set(flags)&risk)-allowed_risk:raise ValueError('Финальная правка нарушает проверку содержания: '+', '.join(flags))
    return flags


def run_final_review(s,client,profile,progress=None,timing=None,limit=None,*,only_units=None,stop_requested=None):
    from .workflow import check_candidate,flags_for,texts_hash,save_unit,event
    setup(s)
    records=s.db.execute('SELECT * FROM workflow_units ORDER BY id').fetchall()
    completed=0
    selected_total=sum(only_units is None or r['id'] in only_units for r in records)
    selected_index=0
    for index,record in enumerate(records,1):
        if only_units is not None and record['id'] not in only_units:continue
        selected_index+=1
        unit=json.loads(record['payload'])
        needed=[p['id'] for n in range(max(0,index-2),min(len(records),index+1))
                for p in json.loads(records[n]['payload'])['parts']]
        rows=s.rows_for(needed)
        texts={p['id']:rows[p['id']]['translation'] for p in unit['parts']}
        digest=texts_hash({'parts':unit['parts'],'texts':texts})
        checkpoint=s.db.execute('SELECT * FROM final_checks WHERE unit_id=?',(unit['id'],)).fetchone()
        if checkpoint:
            if checkpoint['output_hash']!=digest:raise ValueError('Текст изменён после контрольной точки финальной вычитки: '+unit['id'])
            if checkpoint['state'] in ('done','warning'):continue
        if (limit is not None and completed>=limit) or (stop_requested and stop_requested()):return False
        if progress:progress('proofread',selected_index,selected_total,unit['location'])
        neighbours={}
        for label,n in (('before',index-2),('after',index)):
            if 0<=n<len(records):
                neighbour=json.loads(records[n]['payload'])
                neighbours[label]={'source':' '.join(p['source'] for p in neighbour['parts'])[:1200],
                    'translation':' '.join(rows[p['id']]['translation'] or '' for p in neighbour['parts'])[:1600]}
        unit['neighbouring_context']=neighbours
        terms=relevant_terms(' '.join(p['source'] for p in unit['parts']),unit['context'],s.config.glossary)
        oldissues=json.loads(record['issues'])
        oldflags=flags_for(unit,texts,terms)
        if 'source_preserved_untranslated' in oldissues or 'untranslated_source' in json.loads(record['flags']):
            oldflags=sorted(set(oldflags+['untranslated_source']))
        initial=checkpoint['input_hash'] if checkpoint else digest
        changed=bool(checkpoint and checkpoint['changed'])
        start=checkpoint['attempts']+1 if checkpoint else 1
        for attempt in range(start,3):
            candidate=None
            try:
                from .units import model_parts
                candidate,notes=client.proofread(unit,texts,profile,terms)
                flags=check_final_candidate(unit,candidate,terms,oldflags)
                if not isinstance(notes,list) or not all(isinstance(n,str) for n in notes):raise ValueError('Invalid final review issues')
                if model_parts(unit) and 'source_preserved_untranslated' in oldissues and (candidate==texts or set(flags)&{'mostly_english','no_russian'}):
                    raise ValueError('Исходный резерв остался непереведённым')
            except (ValueError,TranslationError) as error:
                notes=['final_review_failed: '+str(error)[:500]]
                state='warning' if attempt==2 else 'pending'
                with s.db:
                    event(s,unit,'final_rejected',False,{'attempt':attempt,'reason':str(error),'candidate':candidate})
                    if state=='warning':
                        save_unit(s,unit,texts,sorted(set(oldflags+['final_review_failed'])),list(dict.fromkeys(oldissues+notes)),
                                  'final_warning',record['review_pass'],final_checkpoint=
                                  (unit['id'],initial,texts_hash({'parts':unit['parts'],'texts':texts}),attempt,state,int(changed),json.dumps(notes,ensure_ascii=False)))
                    else:
                        s.db.execute('INSERT OR REPLACE INTO final_checks VALUES(?,?,?,?,?,?,?)',
                            (unit['id'],initial,texts_hash({'parts':unit['parts'],'texts':texts}),attempt,state,int(changed),json.dumps(notes,ensure_ascii=False)))
            else:
                changed=changed or candidate!=texts
                state='done' if not flags and not notes else 'warning' if attempt==2 else 'pending'
                with s.db:
                    save_unit(s,unit,candidate,flags,notes,'final_proofread',record['review_pass'],getattr(client,'last_details',None),final_checkpoint=
                        (unit['id'],initial,texts_hash({'parts':unit['parts'],'texts':candidate}),attempt,state,int(changed),json.dumps(notes,ensure_ascii=False)))
                texts,oldflags,oldissues=candidate,flags,notes
            if timing:timing.checkpoint()
            if state in ('done','warning'):break
        completed+=1
    return True


def proofread_book(value,client=None,progress=None,prepare_only=False,max_units=None):
    from .recheck import locate_job,prepare_recheck
    from .workflow import resume_workflow
    parent=locate_job(value)
    with Store.open(parent) as s:origin=s.meta('proofread_origin')
    job=parent if origin else prepare_recheck(parent,full=True)
    if prepare_only:return {'job':str(job),'state':'prepared','output':None}
    return resume_workflow(job,client=client,progress=progress,max_units=max_units)


def write_proofread_report(job):
    with Store.open(job) as s:
        rows={r['id']:r for r in s.rows()};cards=[]
        exists=s.db.execute("SELECT 1 FROM sqlite_master WHERE name='final_checks'").fetchone()
        checks={r['unit_id']:dict(r) for r in s.db.execute('SELECT * FROM final_checks')} if exists else {}
        counts={'checked':len(checks),'changed':sum(r['changed'] for r in checks.values()),'warnings':0}
        reasons={'editor_comment':'Лишняя служебная реплика','numbers_changed':'Изменены числа',
                 'repeated_fragment':'Возможный повтор содержания в разных частях абзаца',
                 'final_review_failed':'Не удалось подтвердить финальную правку','too_short':'Возможный пропуск',
                 'untranslated_source':'Сохранён исходный текст без перевода'}
        for r in s.db.execute("SELECT * FROM workflow_units WHERE flags!='[]' OR issues!='[]' ORDER BY id"):
            unit=json.loads(r['payload']);flags=json.loads(r['flags']);issues=json.loads(r['issues']);counts['warnings']+=1
            labels=[('Термин глоссария: '+f.split(':',1)[1]) if f.startswith('glossary:') else reasons.get(f,f) for f in flags]
            texts=''.join('<p><a href="review.html#'+escape(p['id'],quote=True)+'">Оригинал и перевод: '+escape(p['id'])+'</a></p>' for p in unit['parts'])
            source=' '.join(p['source'] for p in unit['parts']);translation=' '.join(rows[p['id']]['translation'] or '' for p in unit['parts'])
            cards.append('<article id="'+escape(unit['id'],quote=True)+'"><h2>'+escape(unit['id'])+' · '+escape(unit['location'])+'</h2><p>'+escape('; '.join(labels+issues))+'</p>'+texts+'<div class="pair"><section><b>Оригинал</b><pre>'+escape(source)+'</pre></section><section><b>Перевод</b><pre>'+escape(translation)+'</pre></section></div></article>')
    body='<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Финальная вычитка</title><style>body{font:17px/1.55 system-ui;max-width:1200px;margin:auto;padding:24px;background:#f4f6f8}article{background:white;border:1px solid #ddd;padding:20px;margin:20px 0}.pair{display:grid;grid-template-columns:1fr 1fr;gap:24px}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}@media(max-width:700px){.pair{grid-template-columns:1fr}}</style><h1>Финальная автоматическая вычитка</h1><p>Проверено фрагментов: '+str(counts['checked'])+'; изменено: '+str(counts['changed'])+'; осталось отмеченных мест: '+str(counts['warnings'])+'.</p><p>Отметки — поводы для сверки, не доказанные ошибки. Автоматическая вычитка не заменяет полную человеческую проверку смысла.</p><p><a href="workflow-report.html">Итог обработки и книга</a> · <a href="review.html">Все блоки</a></p>'+(''.join(cards) or '<p>Оставшихся автоматических замечаний нет.</p>')+'</html>'
    path=Path(job)/'proofread-report.html';temporary=path.with_suffix('.html.tmp');temporary.write_text(body,encoding='utf8');temporary.replace(path)
    return counts
