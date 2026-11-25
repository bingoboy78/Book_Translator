import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from booktranslate.model import Config
from booktranslate.store import Store
from booktranslate.units import UnitModel
from booktranslate.workflow import workflow, resume_workflow
from fixtures import make_epub


class RecordingModel:
    def __init__(self, translations=None):
        self.translations = translations or {}
        self.calls = []
        self.reviews = []
        self.repairs = []
        self.proofs = []

    def identity(self, model):
        return 'fast-test-digest'

    def translate(self, unit, profile, terms):
        self.calls.append(unit['id'])
        out = {}
        for p in unit['parts']:
            if p['source'] in self.translations:
                out[p['id']] = self.translations[p['source']]
            else:
                out[p['id']] = 'Перевод: ' + p['source']
        return out, []

    def review(self, unit, texts, profile, terms):
        self.reviews.append(unit['id'])
        return texts, []

    def repair(self, unit, profile, terms, problems, attempt=1):
        self.repairs.append(unit['id'])
        return {p['id']: 'Исправление ' + p['source'] for p in unit['parts']}, []

    def proofread(self, unit, texts, profile, terms):
        self.proofs.append(unit['id'])
        return texts, []


def custom_epub(dest: Path, paragraphs: list[str]):
    body = ''.join(f'<p>{p}</p>' for p in paragraphs)
    chapter = f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Глава</title></head><body>{body}</body></html>'.encode('utf8')
    opf = b'<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/opf" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>\xd0\x9a\xd0\xbd\xd0\xb8\xd0\xb3\xd0\xb0</dc:title><dc:language>en</dc:language></metadata><manifest><item id="c" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c"/></spine></package>'
    container = b'<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
    with zipfile.ZipFile(dest, 'w') as z:
        z.writestr('mimetype', b'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        z.writestr('META-INF/container.xml', container)
        z.writestr('OEBPS/book.opf', opf)
        z.writestr('OEBPS/chapter.xhtml', chapter)


class FastWorkflowTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).parent / '.tmp'
        base.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_fast_mode_skips_blanket_review_proofread_and_soft_glossary_reruns(self):
        epub = self.root / 'book.epub'
        custom_epub(epub, ['Use clustering.', 'Summary', 'Summary', 'Summary'])
        client = RecordingModel({
            'Use clustering.': 'Используйте метод группировки.',  # omits glossary term -> soft flag only
            'Summary': 'Резюме',
        })
        with patch('booktranslate.workflow.load_glossary', return_value=[{'source': 'clustering', 'target': 'кластеризация'}]):
            result = workflow(epub, self.root / 'jobs', self.root / 'out', client=client, mode='fast')

        # 1 call for 'Глава' (if present) or 'Use clustering.', 1 call for 'Summary' (2 duplicates cached!)
        self.assertEqual(client.reviews, [])
        self.assertEqual(client.repairs, [])
        self.assertEqual(client.proofs, [])
        self.assertLess(len(client.calls), 4)
        self.assertEqual(result['state'], 'requires_review')
        with Store.open(result['job']) as s:
            self.assertEqual(s.meta('workflow')['version'], 2)
            flags = [json.loads(r['flags']) for r in s.db.execute('SELECT flags FROM workflow_units')]
            self.assertTrue(any('glossary:clustering' in fl for fl in flags))
            cached_events = s.db.execute("SELECT count(*) FROM workflow_events WHERE data LIKE '%cached_duplicate%'").fetchone()[0]
            self.assertGreaterEqual(cached_events, 2)

    def test_fast_mode_still_repairs_critical_defects_and_resumes_cache(self):
        epub = self.root / 'nums.epub'
        custom_epub(epub, ['Growth is 25% today.', 'Summary', 'Summary'])

        class DropsNumber(RecordingModel):
            def translate(self, unit, profile, terms):
                self.calls.append(unit['id'])
                out = {}
                for p in unit['parts']:
                    out[p['id']] = 'Рост сегодня.' if '25%' in p['source'] else 'Резюме'
                return out, []

            def review(self, unit, texts, profile, terms):
                self.reviews.append(unit['id'])
                return {k: 'Рост сегодня составляет 25%.' for k in texts}, []

        client = DropsNumber()
        paused = workflow(epub, self.root / 'jobs', self.root / 'out', client=client, max_units=1, mode='fast')
        self.assertEqual(paused['state'], 'paused')

        resumed_client = DropsNumber()
        resumed = resume_workflow(paused['job'], client=resumed_client)
        self.assertEqual(resumed['state'], 'complete')
        self.assertEqual(len(resumed_client.reviews), 1)
        self.assertEqual(resumed_client.repairs, [])
        self.assertEqual(resumed_client.proofs, [])
        with Store.open(resumed['job']) as s:
            texts = [r['translation'] for r in s.rows()]
            self.assertTrue(any('25%' in t for t in texts))

    def test_unit_model_omits_redundant_context_and_empty_fields(self):
        model = UnitModel(Config())
        calls = []

        def fake_req(path, payload):
            calls.append(payload)
            return {'done': True, 'done_reason': 'stop', 'message': {'content': json.dumps({'parts': [{'id': 'b1', 'text': 'Перевод абзаца.'}], 'issues': []})}}

        model.ollama.request = fake_req
        unit = {'id': 'u1', 'parts': [{'id': 'b1', 'source': 'Standalone paragraph text.'}], 'context': 'Standalone paragraph text.', 'section': ''}
        profile = {'title': 'Book', 'domain': 'AI', 'narrator': 'ignore', 'glossary_origin': 'ignore', 'sections': ['S1']}
        model.translate(unit, profile, [])
        sent = calls[0]['messages'][0]['content']
        payload = json.loads(sent.split('\n', 1)[1])
        self.assertNotIn('context_only', payload)
        self.assertNotIn('terminology', payload)
        self.assertNotIn('protected_parts_restored_by_program', payload)
        self.assertNotIn('glossary_origin', payload.get('book_profile', {}))
        self.assertNotIn('context_only', sent)
        self.assertNotIn('ZXU', sent)

    def test_recheck_and_proofread_support_fast_v2_jobs_and_cli_defaults_to_fast(self):
        import contextlib, io
        from booktranslate.cli import main
        from booktranslate.recheck import recheck_book
        from booktranslate.proofread import proofread_book

        epub = self.root / 'book.epub'
        custom_epub(epub, ['Use clustering.'])
        client = RecordingModel({'Use clustering.': 'Используйте метод группировки.'})
        with patch('booktranslate.workflow.load_glossary', return_value=[{'source': 'clustering', 'target': 'кластеризация'}]):
            parent = workflow(epub, self.root / 'jobs', self.root / 'out', client=client, mode='fast')

        rechecked = recheck_book(parent['job'], client=client)
        self.assertNotEqual(rechecked['job'], parent['job'])
        self.assertTrue(Path(rechecked['output']).is_file())

        proofed = proofread_book(parent['job'], client=client)
        self.assertNotEqual(proofed['job'], parent['job'])
        self.assertTrue(Path(proofed['output']).is_file())

        captured = {}
        def fake_workflow(source, jobs_root=None, output_dir=None, **kwargs):
            captured.update(kwargs)
            return {'job': 'j', 'state': 'prepared', 'output': None}
        with patch('booktranslate.workflow.workflow', side_effect=fake_workflow), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['workflow', str(epub)]), 0)
        self.assertEqual(captured.get('mode'), 'fast')


if __name__ == '__main__':
    unittest.main()
