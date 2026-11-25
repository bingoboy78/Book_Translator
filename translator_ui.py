"""Double-click launcher target; no translation starts just by opening the page."""
from pathlib import Path
from booktranslate.store import JobLock
from booktranslate.ui_server import create_app


if __name__=='__main__':
    root=Path(__file__).resolve().parent
    guard=root/'ui-data'/'service';guard.mkdir(parents=True,exist_ok=True)
    with JobLock(guard):
        app=create_app(root)
        app.extensions['translator_queue'].start()
        app.run(host='127.0.0.1',port=8765,debug=False,use_reloader=False,threaded=True)
