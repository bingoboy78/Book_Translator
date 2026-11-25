import tempfile,unittest
from pathlib import Path
import pymupdf
from fixtures import make_pdf
from booktranslate.model import Config
from booktranslate.pipeline import prepare,run_job,status
from booktranslate.store import Store
from booktranslate.export import build_pdf
from test_pipeline import FakeModel


class ReaderPDFTests(unittest.TestCase):
    def test_text_copy_keeps_translations_and_links_without_page_images(self):
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as folder:
            root=Path(folder);source=root/'source.pdf';make_pdf(source)
            job=root/'job';prepare(source,job,Config());run_job(job,client=FakeModel())
            with Store.open(job) as store:
                rows={r['id']:r for r in store.rows()};before=store.meta('document')
                self.assertTrue(any(n['kind']=='image' for n in before['nodes']))
                build_pdf(store,root/'reader.pdf',rows,status(job),reader_copy=True)
                self.assertEqual(store.meta('document'),before)
            with pymupdf.open(root/'reader.pdf') as output:
                text=''.join(p.get_text() for p in output)
                norm=lambda s:''.join(s.split())
                self.assertTrue(all(norm(r['translation']) in norm(text) for r in rows.values()))
                self.assertTrue(all(info['width']<400 and info['height']<400 for p in output for info in p.get_image_info()))
                self.assertNotIn('Изображения исходных страниц',text)
                self.assertNotIn('Проверить:',text)
                self.assertTrue(any(l.get('uri')=='https://example.com/evidence' for p in output for l in p.get_links()))
