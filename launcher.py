"""Windows desktop entry point for BookTranslator.exe (single-instance local web UI)."""
import http.client
import json
import os
from pathlib import Path
import sys
import threading
import time
import webbrowser

from booktranslate.paths import default_data_dir, default_output_dir
from booktranslate.store import JobLock
from booktranslate.ui_server import create_app


DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8765


def is_server_running(port: int, timeout: float = 1.5) -> bool:
    conn = None
    try:
        conn = http.client.HTTPConnection(DEFAULT_HOST, port, timeout=timeout)
        conn.request('GET', '/api/health')
        resp = conn.getresponse()
        if resp.status != 200:
            return False
        data = json.loads(resp.read().decode('utf-8'))
        return data.get('app') == 'local-book-translator'
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def open_browser_when_ready(port: int, url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if is_server_running(port, timeout=1.0):
            webbrowser.open(url)
            return
        time.sleep(0.2)


def configure_stdio(logs_dir: Path) -> None:
    """Ensure Flask/Werkzeug never crash under PyInstaller --noconsole where stdio is None."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = (logs_dir / 'ui-server.log').open('a', encoding='utf-8', buffering=1)
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file


def main() -> None:
    port = int(os.environ.get('BOOKTRANSLATOR_PORT', DEFAULT_PORT))
    url = f'http://{DEFAULT_HOST}:{port}'
    no_browser = os.environ.get('BOOKTRANSLATOR_NO_BROWSER') == '1'

    if is_server_running(port):
        if not no_browser:
            webbrowser.open(url)
        return

    data_dir = Path(os.environ.get('BOOKTRANSLATOR_DATA_DIR') or default_data_dir()).resolve()
    output_dir = Path(os.environ.get('BOOKTRANSLATOR_OUTPUT_DIR') or default_output_dir()).resolve()
    logs_dir = data_dir / 'logs'
    guard_dir = data_dir / 'ui-data' / 'service'
    guard_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    configure_stdio(logs_dir)

    try:
        with JobLock(guard_dir):
            if is_server_running(port):
                if not no_browser:
                    webbrowser.open(url)
                return
            app = create_app(data_dir, output_dir=output_dir)
            app.extensions['translator_queue'].start()
            if not no_browser:
                threading.Thread(target=open_browser_when_ready, args=(port, url), daemon=True).start()
            app.run(host=DEFAULT_HOST, port=port, debug=False, use_reloader=False, threaded=True)
    except RuntimeError:
        # Another BookTranslator instance already holds the service lock; wait for it and open browser.
        if not no_browser:
            open_browser_when_ready(port, url, timeout_s=15.0)


if __name__ == '__main__':
    main()
