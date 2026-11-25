"""Experimental A/B harness only. Never imports its output into a real book."""
from contextlib import closing
from datetime import datetime,timezone
from html import escape
from pathlib import Path
from dataclasses import replace
import json,sqlite3,sys,time,traceback

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from booktranslate.model import Config,atomic_json
from booktranslate.store import JobLock
from booktranslate.units import UnitModel
from booktranslate.quality import relevant_terms,assess
from booktranslate.urls import url_ranges_for_store,URL_RE
from booktranslate.workflow import check_candidate,flags_for
from booktranslate.proofread import check_final_candidate

JOB=ROOT/'jobs'/'auto-20261120-235108-1a92a963'
FOLDER=ROOT/'validation'/'performance-pilot-20261121'


def stamp():return datetime.now(timezone.utc).isoformat()


def packet(units):
    if not units or len({u['location'] for u in units})!=1 or any(u.get('dropcap') for u in units):raise ValueError('Unsafe packet boundaries')
    parts=[dict(p,paragraph_id=u['id']) for u in units for p in u['parts']]
    if len({p['id'] for p in parts})!=len(parts):raise ValueError('Duplicate part ID')
    return {'id':'packet-'+units[0]['id'],'location':units[0]['location'],'section':units[0].get('section',''),
            'context':'\n'.join(dict.fromkeys(u['context'] for u in units))[:1600],
            'parts':parts,'original_units':[u['id'] for u in units]}


def batch_prompt(prompt):
    old='The parts are consecutive fragments of ONE paragraph, not separate dictionary requests. Read the complete paragraph before allocating its translation to the matching parts; preserve emphasis and reference locations. '
    replacement=('The parts are consecutive book fragments. paragraph_id identifies each saved source unit, '
                 'which may be a sentence fragment rather than a complete paragraph. Read adjacent parts for context '
                 'but never merge part IDs or move their content. Preserve headings, emphasis and references. ')
    if old not in prompt:raise ValueError('Production prompt changed; re-review experimental adapter')
    return prompt.replace(old,replacement,1).replace('complete supplied paragraph','complete supplied fragments',1)


class ReadOnlyStore:
    job=JOB
    def __init__(self,db):self.db=db
    def meta(self,key):
        row=self.db.execute('select value from metadata where key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None
    def rows(self):
        result=[]
        for row in self.db.execute('select * from blocks order by seq'):
            r=dict(row);r['meta']=json.loads(r['meta']);r['flags']=json.loads(r['flags']);result.append(r)
        return result


def prepare():
    FOLDER.mkdir(exist_ok=True)
    if (FOLDER/'manifest.json').exists():raise FileExistsError('Preserve previous experiment; choose a new folder')
    with closing(sqlite3.connect((JOB/'state.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row;db.execute('BEGIN');store=ReadOnlyStore(db)
        rows={r['id']:r for r in store.rows()};units=[json.loads(r[0]) for r in db.execute('select payload from workflow_units order by id')]
        cfg=Config(**store.meta('config'));windows=[]
        for i in range(len(units)-3):
            group=units[i:i+4]
            if len({u['location'] for u in group})!=1 or len({u.get('section','') for u in group})!=1:continue
            sources=[p['source'] for u in group for p in u['parts']]
            if any(rows[p['id']]['kind']!='text' for u in group for p in u['parts']):continue
            if not all(12<=len(s)<=350 for s in sources) or not 160<=sum(map(len,sources))<=900:continue
            packed=packet(group)
            terms=relevant_terms(' '.join(sources),packed['context'],cfg.glossary)
            if len(terms)>12:continue
            if int(group[0]['location'].lstrip('p'))<30:continue
            windows.append(group)
        cases=[];used=set()
        for k in range(8):
            target=int((k+.5)*len(windows)/8)
            candidates=windows[target:]+windows[:target]
            group=next(g for g in candidates if not used&{u['id'] for u in g})
            cases.append({'tag':'ordinary','units':group});used.update(u['id'] for u in group)
        predicates=[('url',lambda u,r:bool(URL_RE.search(r['source']))),
                    ('table',lambda u,r:r['kind']=='table_cell'),
                    ('heading',lambda u,r:r['kind']=='heading' and len(r['source'])>12),
                    ('long',lambda u,r:650<len(r['source'])<901),
                    ('reference',lambda u,r:'[' in r['source'] and ']' in r['source']),
                    ('numbers',lambda u,r:'%' in r['source']),
                    ('terminology',lambda u,r:'machine learning' in r['source'].lower()),
                    ('negation',lambda u,r:' not ' in r['source'].lower() and 80<len(r['source'])<300)]
        for tag,predicate in predicates:
            chosen=next((u for u in units if u['id'] not in used and len(u['parts'])==1 and predicate(u,rows[u['parts'][0]['id']]) and not u.get('dropcap')),None)
            if chosen is None:raise ValueError('No edge sample: '+tag)
            cases.append({'tag':tag,'units':[chosen]});used.add(chosen['id'])
        selected=[u for case in cases for u in case['units']]
        indices={u['id']:i for i,u in enumerate(units)};neighbours={}
        for unit in selected:
            neighbours[unit['id']]={}
            for label,index in (('before',indices[unit['id']]-1),('after',indices[unit['id']]+1)):
                if 0<=index<len(units):
                    other=units[index]
                    neighbours[unit['id']][label]={'source':' '.join(p['source'] for p in other['parts'])[:1200],
                        'translation':' '.join(rows[p['id']]['translation'] or '' for p in other['parts'])[:1600]}
        selected_ids={p['id'] for u in selected for p in u['parts']}
        if any(not rows[i]['translation'] for i in selected_ids):raise ValueError('Sample needs saved candidates')
        ranges=url_ranges_for_store(store)
        profile=json.loads((JOB/'book-profile.json').read_text(encoding='utf8'))
        # Match the production brief, never send its full candidate-term inventory.
        profile={k:v for k,v in profile.items() if k not in ('term_candidates','sections')}
        profile['sections']=store.meta('book_profile')['sections'][:5]
        manifest={'created':stamp(),'job':str(JOB),'source_hash':store.meta('source_hash'),
                  'model_digest':store.meta('model_digest'),'config':cfg.to_dict(),'profile':profile,
                  'cases':cases,'neighbours':neighbours,'candidates':{i:rows[i]['translation'] for i in selected_ids},
                  'url_ranges':{i:ranges[i] for i in selected_ids if i in ranges},
                  'unit_count':len(selected),'source_characters':sum(len(p['source']) for u in selected for p in u['parts']),
                  'full_book_units':len(units),'full_book_characters':sum(len(p['source']) for u in units for p in u['parts'])}
        atomic_json(FOLDER/'manifest.json',manifest)
        print(json.dumps({k:manifest[k] for k in ('unit_count','source_characters','full_book_units')},ensure_ascii=False))
        print('Cases:',[(c['tag'],len(c['units'])) for c in cases])


class MeteredModel(UnitModel):
    def __init__(self,config,ranges,arm,phase,case,deadline):
        # JSON snapshots turn tuples into lists; restore the live-store input type.
        super().__init__(config,{key:[tuple(span) for span in spans] for key,spans in ranges.items()});self.measurements=[]
        original=self.ollama.request
        def request(path,payload=None):
            if time.monotonic()>deadline:raise TimeoutError('Experiment deadline')
            self.ollama.config=replace(config,timeout=max(1,min(120,deadline-time.monotonic())),retries=1)
            if arm=='packet' and payload and isinstance(payload.get('format'),dict) and len(case['units'])>1:
                payload['messages'][0]['content']=batch_prompt(payload['messages'][0]['content'])
            start=time.perf_counter();data=None
            try:return_data=original(path,payload);data=return_data;return return_data
            finally:
                metric={'arm':arm,'phase':phase,'case':case['index'],'seconds':time.perf_counter()-start,
                        'prompt_bytes':len(payload['messages'][0]['content'].encode('utf8')) if payload else 0}
                if isinstance(data,dict):metric.update({k:data.get(k) for k in ('done_reason','prompt_eval_count','eval_count','prompt_eval_duration','eval_duration','load_duration','total_duration')})
                self.measurements.append(metric)
                with open(FOLDER/'requests.jsonl','a',encoding='utf8') as log:log.write(json.dumps(metric)+'\n')
        self.ollama.request=request


def report(manifest,results,error=None):
    summary={}
    for arm in ('baseline','packet'):
        summary[arm]={}
        for phase in ('translate','review','proofread'):
            rows=[r for r in results if r['arm']==arm and r['phase']==phase]
            summary[arm][phase]={'seconds':sum(r['seconds'] for r in rows),'cases':len(rows),
                                 'requests':sum(len(r['requests']) for r in rows),'failed_cases':sum(bool(r.get('error')) for r in rows),
                                 'flagged_parts':sum(bool(fs) for r in rows for fs in r.get('flags',{}).values())}
    data={'created':stamp(),'sample_units':manifest['unit_count'],'source_characters':manifest['source_characters'],
          'summary':summary,'cases':results,'error':error,'model_or_settings_changed':False,
          'scope':'Independent stages with identical saved candidates; no recovery-queue timing; not a full-book quality guarantee'}
    atomic_json(FOLDER/'results.json',data)
    grouped={(r['phase'],r['case'],r['arm']):r for r in results};cards=[]
    for phase in ('translate','review','proofread'):
        for index,case in enumerate(manifest['cases']):
            for unit in case['units']:
                for p in unit['parts']:
                    source=escape(p['source']);original=escape(manifest['candidates'][p['id']])
                    columns=[]
                    for arm in ('baseline','packet'):
                        result=grouped.get((phase,index,arm),{});text=result.get('texts',{}).get(p['id'],'—')
                        flags=result.get('flags',{}).get(p['id'],[])
                        columns.append('<section><b>'+arm+'</b><pre>'+escape(text)+'</pre><small>'+escape(', '.join(flags))+'</small></section>')
                    cards.append('<article><h3>'+escape(phase+' · '+case['tag']+' · '+p['id']+' · '+unit['location'])+'</h3><pre>'+source+'</pre><details><summary>Сохранённый перевод до эксперимента</summary><pre>'+original+'</pre></details><div class="pair">'+''.join(columns)+'</div></article>')
    html='<!doctype html><meta charset="utf-8"><title>Контроль пакетного перевода</title><style>body{font:17px/1.5 system-ui;max-width:1250px;margin:auto;padding:24px;background:#f4f6f8}article{background:white;padding:20px;margin:20px 0}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}.pair{display:grid;grid-template-columns:1fr 1fr;gap:25px}@media(max-width:700px){.pair{grid-template-columns:1fr}}</style><h1>Контроль пакетного перевода</h1><p>Экспериментальные результаты не применены к книге. Смысл требует отдельной оценки; автоматические отметки не являются доказательством качества.</p><pre>'+escape(json.dumps(summary,ensure_ascii=False,indent=2))+'</pre>'+''.join(cards)
    (FOLDER/'comparison.html').write_text(html,encoding='utf8')


def run():
    manifest=json.loads((FOLDER/'manifest.json').read_text(encoding='utf8'))
    if (FOLDER/'results.json').exists() or (FOLDER/'ready.json').exists():raise FileExistsError('Experiment already started')
    cfg=Config(**manifest['config']);results=[];failure=None
    deadline=time.monotonic()+45*60
    from booktranslate.ui_catalog import external_busy
    if external_busy(ROOT):raise RuntimeError('Production worker is active; refuse overlapping benchmark')
    # Production queue checks this OS lock before taking the next book.
    with JobLock(ROOT/'jobs'):
        atomic_json(FOLDER/'ready.json',{'created':stamp(),'pid':__import__('os').getpid(),'status':'benchmark_holds_queue_lock'})
        try:
            check=UnitModel(replace(cfg,timeout=60,retries=1))
            if check.identity(cfg.model)!=manifest['model_digest']:raise ValueError('Model identity changed')
            # Exclude warmup and any previous request cancellation from measured arms.
            check.ollama.request('/api/chat',{'model':cfg.model,'stream':False,'messages':[{'role':'user','content':'Translate to Russian: product management'}],
                'options':{'num_ctx':cfg.num_ctx,'num_predict':64,'temperature':0,'seed':42}})
            for phase_index,phase in enumerate(('translate','review','proofread')):
                for index,raw_case in enumerate(manifest['cases']):
                    case=dict(raw_case,index=index)
                    arms=('baseline','packet') if (index+phase_index)%2==0 else ('packet','baseline')
                    for arm in arms:
                        if time.monotonic()>deadline:raise TimeoutError('Experiment reached 45-minute limit')
                        model=MeteredModel(cfg,manifest['url_ranges'],arm,phase,case,deadline)
                        groups=case['units'] if arm=='baseline' or len(case['units'])==1 else [packet(case['units'])]
                        texts={};notes=[];errors=[];flags={};start=time.perf_counter()
                        for unit in groups:
                            try:
                                terms=relevant_terms(' '.join(p['source'] for p in unit['parts']),unit['context'],cfg.glossary)
                                prior={p['id']:manifest['candidates'][p['id']] for p in unit['parts']}
                                if phase=='translate':candidate,issues=model.translate(unit,manifest['profile'],terms)
                                elif phase=='review':candidate,issues=model.review(unit,prior,manifest['profile'],terms)
                                else:
                                    first=unit.get('original_units',[unit['id']])[0];last=unit.get('original_units',[unit['id']])[-1]
                                    unit['neighbouring_context']={}
                                    if 'before' in manifest['neighbours'][first]:unit['neighbouring_context']['before']=manifest['neighbours'][first]['before']
                                    if 'after' in manifest['neighbours'][last]:unit['neighbouring_context']['after']=manifest['neighbours'][last]['after']
                                    candidate,issues=model.proofread(unit,prior,manifest['profile'],terms)
                                check_candidate(unit,candidate)
                                if phase=='proofread':check_final_candidate(unit,candidate,terms,flags_for(unit,prior,terms))
                                texts.update(candidate);notes.extend(issues)
                                for p in unit['parts']:
                                    part_terms=relevant_terms(p['source'],unit['context'],cfg.glossary)
                                    flags[p['id']]=assess(p['source'],candidate[p['id']],part_terms)
                            except Exception as error:
                                errors.append({'unit':unit['id'],'type':type(error).__name__,'message':str(error)[:500]})
                        result={'phase':phase,'case':index,'tag':case['tag'],'arm':arm,'seconds':time.perf_counter()-start,
                                'texts':texts,'flags':flags,'issues':notes,'error':errors,'requests':model.measurements}
                        results.append(result);report(manifest,results)
                        print(json.dumps({'phase':phase,'case':index+1,'cases':len(manifest['cases']),'arm':arm,'seconds':round(result['seconds'],2),'requests':len(model.measurements),'errors':len(errors)}),flush=True)
        except BaseException as error:
            failure={'type':type(error).__name__,'message':str(error),'traceback':traceback.format_exc()}
        finally:
            report(manifest,results,failure)
            atomic_json(FOLDER/'finished.json',{'finished':stamp(),'error':failure,'measured_cases':len(results),'status':'lock_released_on_exit'})
    print('BENCHMARK FINISHED; production queue lock released.',flush=True)


if __name__=='__main__':prepare() if sys.argv[1]=='prepare' else run()
