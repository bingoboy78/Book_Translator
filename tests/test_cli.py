import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout,redirect_stderr
from pathlib import Path
from fixtures import make_epub
try:
    from booktranslate.cli import main
    from pdf_translator_server import create_app
    READY=True
except ImportError:READY=False


class CliTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(READY,'New CLI/server not implemented')
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.source=self.root/'source.epub';make_epub(self.source)

    def call(self,args):
        log=io.StringIO()
        with redirect_stdout(log),redirect_stderr(log):code=main(args)
        return code,log.getvalue()

    def test_prepare_status_report_and_existing_output_refusal(self):
        job=self.root/'job'
        code,_=self.call(['prepare',str(self.source),'--job',str(job)])
        self.assertEqual(code,0)
        code,log=self.call(['status',str(job)])
        self.assertEqual(code,0);self.assertIn('pending',log)
        code,_=self.call(['report',str(job)])
        self.assertEqual(code,0);self.assertTrue((job/'review.html').is_file())
        out=self.root/'out.epub'
        code,log=self.call(['export',str(job),'--output',str(out)])
        self.assertNotEqual(code,0);self.assertFalse(out.exists())

    def test_local_api_requires_token_and_never_writes_fixed_input(self):
        app=create_app(self.root/'api','test-token');c=app.test_client()
        data={'file':(io.BytesIO(self.source.read_bytes()),'../book.epub')}
        self.assertEqual(c.post('/translate',data=data).status_code,401)
        data={'file':(io.BytesIO(self.source.read_bytes()),'../book.epub')}
        response=c.post('/translate',data=data,headers={'Authorization':'Bearer test-token'})
        self.assertEqual(response.status_code,201,response.get_json())
        self.assertFalse((self.root/'input.pdf').exists())
        payload=response.get_json();self.assertGreater(payload['pending'],0)
        self.assertEqual(c.get('/jobs/'+payload['id'],headers={'Authorization':'Bearer test-token'}).status_code,200)

    def test_browser_origin_is_rejected_even_with_token(self):
        app=create_app(self.root/'api','test-token')
        response=app.test_client().get('/jobs/missing',headers={'Authorization':'Bearer test-token','Origin':'https://evil.example'})
        self.assertEqual(response.status_code,403)


if __name__=='__main__':unittest.main()
