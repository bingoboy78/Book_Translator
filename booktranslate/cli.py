import argparse
from collections import Counter
from datetime import datetime
import importlib.metadata
import json
from pathlib import Path
import re
import sys
from .progress import ProgressReporter
from .model import Config
from .quality import load_glossary
from .pipeline import prepare,run_job,status
from .export import export_job,write_report
from .store import Store,JobLock
from .translation import Ollama, select_installed_model


def parse_pages(value):
    if not value:return None
    result=set()
    for part in value.split(','):
        pair=part.strip().split('-')
        if len(pair)>2:raise ValueError('Pages: use 1-3,5')
        lo=int(pair[0]);hi=int(pair[-1])
        if not 1<=lo<=hi<=10000:raise ValueError('Invalid page range')
        result.update(range(lo-1,hi))
    return sorted(result)


def config_args(p):
    p.add_argument('--model',default='translategemma:12b')
    p.add_argument('--glossary')
    p.add_argument('--num-ctx',type=int,default=4096)
    p.add_argument('--max-chars',type=int,default=900)
    p.add_argument('--num-predict',type=int,default=2048)
    p.add_argument('--source-lang',choices=['en','he'],default='en')
    p.add_argument('--ocr',action='store_true')
    p.add_argument('--ocr-language',default='eng')
    p.add_argument('--pages',help='PDF pages, e.g. 1-3,8; output is explicitly a sample')


def make_config(a):
    return Config(model=a.model,num_ctx=a.num_ctx,max_chars=a.max_chars,num_predict=a.num_predict,
                  source_lang=a.source_lang,ocr=a.ocr,ocr_language=a.ocr_language,
                  glossary=load_glossary(a.glossary) if a.glossary else [])


def parser():
    p=argparse.ArgumentParser(description='Локальный перевод PDF/EPUB с сохранением прогресса')
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('auto-model',help='Определить установленную TranslateGemma без генерации')
    a=sub.add_parser('workflow',help='Автоматически перевести, проверить, исправить и собрать книгу');a.add_argument('source');a.add_argument('--jobs-root');a.add_argument('--output-dir');a.add_argument('--max-units',type=int,help=argparse.SUPPRESS);a.add_argument('--prepare-only',action='store_true',help='Подготовить и проверить извлечение без перевода');a.add_argument('--editorial-all',action='store_true',help='Полная редактура и вычитка каждого фрагмента (медленный режим v1)')
    a=sub.add_parser('workflow-resume',help='Продолжить автоматическую обработку');a.add_argument('job');a.add_argument('--max-units',type=int,help=argparse.SUPPRESS)
    a=sub.add_parser('workflow-recheck',help='Перепроверить замечания готовой книги и собрать новую версию');a.add_argument('job');a.add_argument('--prepare-only',action='store_true',help='Только подготовить отдельное задание без модели')
    a=sub.add_parser('workflow-proofread',help='Финальная вычитка всей готовой книги в отдельном задании');a.add_argument('job');a.add_argument('--prepare-only',action='store_true');a.add_argument('--max-units',type=int,help=argparse.SUPPRESS)
    a=sub.add_parser('prepare',help='Извлечь книгу без обращения к модели');a.add_argument('source');a.add_argument('--job',required=True);config_args(a)
    a=sub.add_parser('run',help='Перевести или продолжить задание');a.add_argument('job');a.add_argument('--limit',type=int);a.add_argument('--retry-review',action='store_true')
    for name in ['status','report']:
        a=sub.add_parser(name);a.add_argument('job')
    a=sub.add_parser('export');a.add_argument('job');a.add_argument('--output',required=True);a.add_argument('--allow-review',action='store_true')
    a=sub.add_parser('review');a.add_argument('job');a.add_argument('--block',required=True);a.add_argument('--text-file',required=True);a.add_argument('--note',required=True)
    a=sub.add_parser('glossary-candidates',help='Черновой список повторяющихся терминов по всей книге');a.add_argument('job');a.add_argument('--output',required=True)
    a=sub.add_parser('doctor');a.add_argument('--model',default='translategemma:12b')
    a=sub.add_parser('translate',help='Подготовить, перевести и экспортировать');a.add_argument('--input',default='input.pdf');a.add_argument('--output');a.add_argument('--job');a.add_argument('--limit',type=int);a.add_argument('--allow-review',action='store_true');a.add_argument('--fast',action='store_true',help='Совместимость: v2 всегда использует один контролируемый проход');a.add_argument('--extract-glossary',action='store_true');config_args(a)
    return p


def candidates(job,destination):
    with Store.open(job) as s:
        words=re.findall(r'[a-z][a-z-]{2,}', ' '.join(r['source'] for r in s.rows()).lower())
    stop=set('the and that this with from into they their have has not are was were been will would could should for you your our its can more than which what when where also only such these those about some other all but how one two may use used using'.split())
    counts=Counter(' '.join(words[i:i+n]) for n in (1,2,3) for i in range(len(words)-n+1)
                   if not any(w in stop for w in words[i:i+n]))
    entries=[{'source':term,'target':'','context':'','definition':'','variants':[],'occurrences':count}
             for term,count in counts.most_common(100) if count>=3]
    data={'instructions':'Черновик по всей книге, не профессиональный словарь. Заполните target и context; удалите нерелевантные записи. Пустые переводы не принимаются.', 'entries':entries}
    with open(destination,'x',encoding='utf8') as f:json.dump(data,f,ensure_ascii=False,indent=2)


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    if args and args[0].startswith('--') and args[0] not in ('--help','-h'):args.insert(0,'translate')
    a=parser().parse_args(args)
    job=getattr(a,'job',None)
    try:
        if a.command in ('workflow','workflow-resume','workflow-recheck','workflow-proofread'):
            from .workflow import workflow,resume_workflow
            with ProgressReporter() as progress:
                if a.command=='workflow':result=workflow(a.source,a.jobs_root,a.output_dir,progress=progress,max_units=a.max_units,prepare_only=a.prepare_only,mode='full' if a.editorial_all else 'fast')
                elif a.command=='workflow-recheck':
                    from .recheck import recheck_book
                    result=recheck_book(a.job,progress=progress,prepare_only=a.prepare_only)
                elif a.command=='workflow-proofread':
                    from .proofread import proofread_book
                    result=proofread_book(a.job,progress=progress,prepare_only=a.prepare_only,max_units=a.max_units)
                else:result=resume_workflow(a.job,progress=progress,max_units=a.max_units)
            print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
            if result.get('timing'):
                from .metrics import summary_lines
                print('\n'+'\n'.join(summary_lines(result))+'\n',flush=True)
            if result.get('output'):
                print('Книга: '+result['output'],flush=True)
                print('Отчёт: '+str(Path(result['job'])/'workflow-report.html'),flush=True)
                if result.get('untranslated_units'):
                    print('Внимание: исходные фрагменты без перевода: '+str(result['untranslated_units'])+'. Они отмечены в отчёте; перевод книги неполный.',flush=True)
            return 0
        if a.command=='auto-model':
            print(select_installed_model(Ollama(Config(timeout=10,retries=1)).models()));return 0
        if a.command=='prepare':
            print(json.dumps(prepare(a.source,a.job,make_config(a),parse_pages(a.pages)),ensure_ascii=False,indent=2))
            print('Отчёт:',write_report(a.job));return 0
        if a.command=='doctor':
            packages={name:importlib.metadata.version(name) for name in ['PyMuPDF','reportlab','lxml','Flask']}
            client=Ollama(Config(model=a.model));models=client.models()
            print(json.dumps({'python':sys.version.split()[0],'packages':packages,'models':[m['name'] for m in models]},ensure_ascii=False,indent=2))
            client.identity(a.model);print('Модель доступна. Генерация не запускалась.');return 0
        if a.command=='status':print(json.dumps(status(a.job),ensure_ascii=False,indent=2));return 0
        if a.command=='report':print(write_report(a.job));return 0
        if a.command=='review':
            text=Path(a.text_file).read_text(encoding='utf-8-sig')
            with JobLock(a.job),Store.open(a.job) as s:s.validate();s.review(a.block,text,a.note)
            print(write_report(a.job));return 0
        if a.command=='glossary-candidates':candidates(a.job,a.output);print(a.output);return 0
        if a.command=='export':
            print(export_job(a.job,a.output,a.allow_review));return 0
        if a.command=='translate':
            source=Path(a.input).resolve()
            output=Path(a.output).resolve() if a.output else source.with_name(source.stem+'_ru'+source.suffix.lower())
            if output==source:raise ValueError('Output must not replace input')
            if output.exists():raise FileExistsError('Output already exists; choose a new name')
            job=a.job or str(Path('jobs')/(datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+source.stem[:40]))
            a.job=job
            prepare(source,job,make_config(a),parse_pages(a.pages))
            if a.extract_glossary:
                path=Path(job)/'glossary-candidates.json';candidates(job,path);print(path);return 0
        result=run_job(job,limit=a.limit,retry_review=getattr(a,'retry_review',False),
                       progress=lambda bid,loc,state:print(f'{bid} · {loc}: '+{'translating':'переводится, ожидаем ответ модели…','done':'переведён','needs_review':'переведён, нужна проверка','generation_failed':'не переведён: лимит ответа; продолжаем следующие блоки, этот требует повтора'}.get(state,state),flush=True))
        print(json.dumps(result,ensure_ascii=False,indent=2));print('Отчёт:',write_report(job))
        if a.command=='translate' and not result['pending']:print(export_job(job,output,a.allow_review))
        return 1 if result['errors'] else 0
    except KeyboardInterrupt:
        print('\nОстановлено. Завершённые блоки сохранены; используйте run с тем же каталогом задания.',file=sys.stderr)
        if job and (Path(job)/'state.sqlite3').exists():write_report(job)
        return 130
    except Exception as e:
        print('Ошибка:',str(e),file=sys.stderr)
        if job and (Path(job)/'state.sqlite3').exists():
            try:print('Отчёт:',write_report(job),file=sys.stderr)
            except Exception:pass
        return 1
