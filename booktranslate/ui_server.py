"""Browser UI on loopback, separate from the existing token-protected local API."""
from pathlib import Path
from urllib.parse import urlsplit
import hmac,json,os,re,secrets,uuid
from flask import Flask,request,jsonify,render_template,send_file,send_from_directory,abort
from werkzeug.exceptions import HTTPException
from .ui_queue import TranslationQueue
from .ui_catalog import catalog,job_view,scoped_job,PHASES
from .paths import resource_root

WEB=Path(__file__).with_name('web')


def create_app(root=None,*,csrf_token=None,output_dir=None):
    root=Path(root or Path(__file__).resolve().parents[1]).resolve()
    out_dir=Path(output_dir).resolve() if output_dir else (root/'translated').resolve()
    app=Flask(__name__,template_folder=str(WEB),static_folder=str(WEB),static_url_path='/static')
    app.config['MAX_CONTENT_LENGTH']=512*1024*1024
    csrf=csrf_token or secrets.token_urlsafe(32);queue=TranslationQueue(root,output_dir=out_dir)
    app.extensions['translator_queue']=queue

    @app.before_request
    def protect():
        if request.remote_addr not in ('127.0.0.1','::1',None) or request.host.split(':')[0] not in ('127.0.0.1','localhost'):
            return jsonify(error='Доступ разрешён только с этого компьютера.'),403
        origin=request.headers.get('Origin')
        if origin and origin!=request.host_url.rstrip('/'):
            return jsonify(error='Запрос с другой страницы отклонён.'),403
        if request.method not in ('GET','HEAD','OPTIONS') and not hmac.compare_digest(request.headers.get('X-Translator-CSRF',''),csrf):
            return jsonify(error='Обновите страницу переводчика и повторите действие.'),403

    @app.after_request
    def headers(response):
        response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.errorhandler(Exception)
    def failed(error):
        code=error.code if isinstance(error,HTTPException) else 400
        message='Файл больше 512 МБ. Используйте поле полного пути.' if code==413 else str(error)
        return jsonify(error=message),code

    @app.get('/')
    def home():return render_template('index.html',csrf=csrf)

    @app.get('/api/health')
    def health():return jsonify(app='local-book-translator',version=1)

    @app.get('/api/state')
    def state():
        books=catalog(root);by_job={v['id']:v for v in books}
        for view in books:
            view['has_log']=legacy_log(view['id']) is not None
            view['stopping']=(root/'jobs'/view['id']/'workflow'/'stop.request').is_file() if view['status']=='running' else False
        tasks=queue.tasks();latest={};latest_source={t['source_hash']:t['id'] for t in tasks}
        for task in tasks:
            if task['job']:latest[task['job']]=task['id']
        for task in tasks:
            if latest_source[task['source_hash']]!=task['id']:continue
            if task['job'] and latest[task['job']]!=task['id']:continue
            jid=Path(task['job']).name if task['job'] else None
            if jid in by_job:
                view=by_job[jid];view['task_id']=task['id'];view['has_log']=True
                if view['status']=='running' and queue.is_stopping(task['id']):view['stopping']=True
                if task['status']=='running' and view['status']=='running':
                    p=json.loads(task['progress'] or '{}')
                    if p.get('phase')=='verify':view.update(phase='verify',stage=PHASES['verify'][0],step=6,done=0,total=1,percent=None)
                if task['status']=='error' and view['status'] not in ('running','complete','warning','incomplete'):view.update(status='error',error=task['error'])
                elif task['status']=='queued' and view['status'] not in ('running','complete','warning','incomplete'):view.update(status='queued',stage='Ожидание очереди',step=0)
                elif task['status']=='cancelled' and view['status'] in ('paused','error'):view['status']='cancelled'
            elif not jid and task['status']!='done':
                p=json.loads(task['progress'] or '{}');phase=p.get('phase','prepare')
                books.insert(0,{'id':'task-'+task['id'],'task_id':task['id'],'name':Path(task['source']).stem,
                    'source':task['source'],'created':task['created'],'status':task['status'],
                    'phase':phase,'stage':PHASES.get(phase,('Подготовка',1))[0],'step':PHASES.get(phase,('',1))[1],
                    'done':p.get('done',0),'total':p.get('total',0),'percent':None,'error':task['error'],'has_log':True,
                    'stopping':queue.is_stopping(task['id']),'output':None,'reports':{},'volume':{},'timing':{},'review_units':0,'untranslated_units':0})
        try:
            from .quality import load_glossary
            glossary_count=len(load_glossary(resource_root()/'glossary.example.json'))
        except (OSError,ValueError):glossary_count=None
        books.sort(key=lambda b:({'running':2,'queued':1}.get(b['status'],0),b['created']),reverse=True)
        return jsonify(books=books[:40],pending=len(queue.pending()),glossary_terms=glossary_count)

    def submitted(result):
        key=result['id'];result['focus_id']=key if key.startswith('auto-') else 'task-'+key
        return jsonify(result),202

    @app.post('/api/start')
    def start():return submitted(queue.enqueue((request.get_json(silent=True) or {}).get('path','')))

    @app.post('/api/upload')
    def upload():
        file=request.files.get('file')
        if file is None or not file.filename:raise ValueError('Выберите PDF или EPUB.')
        name=file.filename.replace('\\','/').split('/')[-1];suffix=Path(name).suffix.lower()
        if suffix not in ('.pdf','.epub'):raise ValueError('Поддерживаются PDF и EPUB.')
        folder=queue.data/'uploads'/uuid.uuid4().hex;folder.mkdir(parents=True)
        name=re.sub(r'[<>:"|?*\x00-\x1f]','_',Path(name).stem)[:100]+suffix
        source=folder/name;file.save(source)
        return submitted(queue.enqueue(source))

    @app.post('/api/jobs/<jid>/resume')
    def resume(jid):return submitted(queue.resume(root/'jobs'/jid))

    @app.post('/api/tasks/<token>/retry')
    def retry(token):
        task=next((t for t in queue.tasks() if t['id']==token),None)
        if not task:abort(404)
        return submitted(queue.resume(task['job']) if task['job'] else queue.enqueue(task['source']))

    @app.post('/api/books/<key>/stop')
    def stop_book(key):
        result=queue.request_stop(key,cancel=False);result['focus_id']=key
        return jsonify(result)

    @app.post('/api/books/<key>/cancel')
    def cancel_book(key):
        result=queue.request_stop(key,cancel=True);result['focus_id']=key
        return jsonify(result)

    def artifact(jid,kind):
        job=scoped_job(root,root/'jobs'/jid);view=job_view(root,job)
        if kind=='book':
            path=Path(view['output']) if view['output'] else None
            if path is None or not path.is_file() or not path.resolve().is_relative_to(out_dir):abort(404)
            return path
        if kind in ('workflow-report.html','proofread-report.html','review.html'):
            path=job/kind
            if path.is_file():return path
        abort(404)

    @app.get('/api/jobs/<jid>/<kind>')
    def get_artifact(jid,kind):
        path=artifact(jid,kind)
        return send_file(path,as_attachment=False)

    @app.post('/api/jobs/<jid>/folder')
    def folder(jid):
        path=artifact(jid,'book')
        if os.name!='nt':raise ValueError('Открытие папки доступно в Windows.')
        os.startfile(str(path.parent));return jsonify(ok=True)

    @app.get('/files/<jid>/<path:name>')
    def report(jid,name):
        try:job=scoped_job(root,root/'jobs'/jid)
        except ValueError:abort(404)
        path=(job/name).resolve()
        allowed={'workflow-report.html','proofread-report.html','review.html','report.json','source.pdf','source.epub','editorial-history.json','book-profile.json','glossary-used.json'}
        if not path.is_relative_to(job) or not (name in allowed or (name.startswith('assets/') and path.suffix.lower()=='.png')) or not path.is_file():abort(404)
        if path.suffix=='.html':
            text=path.read_text(encoding='utf8')
            text=re.sub(r'href="file:[^"]+"','href="/api/jobs/'+jid+'/book"',text)
            return text
        return send_file(path)

    def legacy_log(key):
        if re.fullmatch(r'auto-[A-Za-z0-9-]+',key):
            for manifest in (root/'validation').glob('active-*.json'):
                try:
                    data=json.loads(manifest.read_text(encoding='utf-8-sig'))
                    path=Path(data['log'])
                    if data.get('job')==str(root/'jobs'/key) and path.is_file() and path.resolve().is_relative_to(root/'logs'):return path
                except (OSError,ValueError,KeyError):continue
        return None

    @app.get('/api/logs/<key>')
    def logs(key):
        task=next((t for t in queue.tasks() if t['id']==key),None)
        path=Path(task['log']) if task else legacy_log(key)
        if path is None or not path.is_file() or not path.resolve().is_relative_to(root/'logs'):abort(404)
        return send_file(path,mimetype='text/plain; charset=utf-8')

    return app
