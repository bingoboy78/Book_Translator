"""Optional loopback API. Upload prepares a unique resumable job, never translates implicitly."""
import hmac
from pathlib import Path
import re
import secrets
import uuid
from flask import Flask,request,jsonify,send_file
from booktranslate.model import Config
from booktranslate.pipeline import prepare,status,run_job
from booktranslate.export import export_job,write_report


def create_app(root=None,token=None):
    root=Path(root or Path(__file__).parent/'server-data').resolve();root.mkdir(parents=True,exist_ok=True)
    if token is None:
        token_file=root/'api-token.txt'
        if token_file.exists():token=token_file.read_text(encoding='utf8').strip()
        else:
            token=secrets.token_urlsafe(32)
            with token_file.open('x',encoding='utf8') as f:f.write(token)
    app=Flask(__name__);app.config['MAX_CONTENT_LENGTH']=128*1024*1024

    @app.before_request
    def authorize():
        if request.remote_addr not in ('127.0.0.1','::1',None):return jsonify(error='Loopback only'),403
        if request.headers.get('Origin'):return jsonify(error='Browser-origin requests are not accepted'),403
        if not hmac.compare_digest(request.headers.get('Authorization',''),'Bearer '+token):
            return jsonify(error='Local API token required'),401

    @app.errorhandler(Exception)
    def failed(e):
        from werkzeug.exceptions import HTTPException
        if isinstance(e,HTTPException):return jsonify(error=e.description),e.code
        code=409 if isinstance(e,(FileExistsError,RuntimeError)) else 400
        return jsonify(error=str(e)),code

    def job_path(jid):
        if not re.fullmatch('[a-f0-9]{32}',jid):raise ValueError('Invalid job id')
        path=root/'jobs'/jid
        if not (path/'state.sqlite3').is_file():raise FileNotFoundError('Unknown job')
        return path

    @app.post('/translate')
    def upload():
        file=request.files.get('file')
        if file is None or not file.filename:return jsonify(error='No file'),400
        ext=Path(file.filename).suffix.lower()
        if ext not in ('.pdf','.epub'):return jsonify(error='Expected PDF or EPUB'),400
        jid=uuid.uuid4().hex;incoming=root/'uploads'/jid;incoming.mkdir(parents=True)
        source=incoming/('source'+ext);file.save(source)
        config=Config(model=request.form.get('model','translategemma:12b'))
        result=prepare(source,root/'jobs'/jid,config);write_report(root/'jobs'/jid)
        return jsonify(id=jid,**result),201

    @app.get('/jobs/<jid>')
    def get_status(jid):return jsonify(id=jid,**status(job_path(jid)))

    @app.post('/jobs/<jid>/run')
    def run(jid):
        job=job_path(jid);body=request.get_json(silent=True) or {};limit=int(body.get('limit',1))
        if not 1<=limit<=100:raise ValueError('API batch limit is 1..100')
        try:result=run_job(job,limit=limit)
        finally:write_report(job)
        return jsonify(result)

    @app.post('/jobs/<jid>/export')
    def export(jid):
        job=job_path(jid);body=request.get_json(silent=True) or {}
        from booktranslate.store import Store
        with Store.open(job) as s:ext=s.meta('document')['format']
        dest=export_job(job,job/('translation.'+ext),allow_review=body.get('allow_review') is True)
        return send_file(dest,as_attachment=True)
    return app


if __name__=='__main__':
    print('Локальный API: 127.0.0.1:5000. Токен находится в server-data/api-token.txt; не публикуйте его.')
    create_app().run(host='127.0.0.1',port=5000,debug=False,use_reloader=False,threaded=False)
