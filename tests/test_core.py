import tempfile
import unittest


class NumericFormatTests(unittest.TestCase):
    def test_thousands_and_decimal_formats_keep_the_same_value(self):
        from booktranslate.quality import assess
        for source,target in [('5,000','5000'),('50,000','50 000'),('$2,655,000','2\u00a0655\u00a0000 долларов'),
                              ('12,500.75','12\u202f500,75'),('55%','55 %')]:
            self.assertNotIn('numbers_changed',assess(source,target),(source,target))

    def test_changed_values_units_and_repetition_are_still_detected(self):
        from booktranslate.quality import assess
        for source,target in [('5,000','5'),('5.000','5000'),('100%','100'),('5,000 and 5,000','5000')]:
            self.assertIn('numbers_changed',assess(source,target),(source,target))

    def test_ordinals_and_small_integer_words_match_natural_russian(self):
        from booktranslate.quality import assess
        for source,target in [
            ('14th century England.','Англия XIV века.'),
            ('Top 75th percentile and bottom 25th percentile.','Верхние 75% и нижние 25%.'),
            ('The 2 Sigma Problem.','Проблема двух сигм.'),
        ]:
            self.assertNotIn('numbers_changed',assess(source,target),(source,target))
from pathlib import Path

try:
    from booktranslate.model import Block, Config, split_text, sha256
    from booktranslate.store import Store, JobLock
    from booktranslate.quality import assess, load_glossary, relevant_terms
    READY = True
except ImportError:
    READY = False


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(READY, 'New core is not implemented')
        base=Path(__file__).parent/'.tmp'; base.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_split_is_lossless_and_bounded_even_long_word(self):
        for text in ['word '*2000, 'a'*5001, 'First.\n\nSecond paragraph! '*100]:
            pieces = split_text(text, 300)
            self.assertEqual(''.join(pieces), text)
            self.assertTrue(all(0 < len(s) <= 300 for s in pieces))

    def test_resume_persists_translation_and_rejects_new_config(self):
        source = self.root/'input.pdf'
        source.write_bytes(b'original')
        job = self.root/'job'
        with Store.create(job, source, Config(), {'nodes': []}, [Block('b1', 'Revenue 25%', 'text', 'p1')]) as s:
            s.save_result('b1', 'Выручка 25%', [], {'done_reason': 'stop'})
        with Store.open(job) as s:
            self.assertEqual(s.rows()[0]['translation'], 'Выручка 25%')
            self.assertEqual(s.rows()[0]['status'], 'done')
            with self.assertRaises(ValueError):
                s.validate(Config(model='other'))
            source.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                s.validate()

    def test_review_requires_real_text_and_records_decision(self):
        f=self.root/'s.pdf'; f.write_bytes(b'source')
        with Store.create(self.root/'job',f,Config(),{},[Block('x','Revenue 25%','text','p1')]) as s:
            s.save_result('x','Выручка', ['numbers_changed'], {})
            self.assertEqual(s.rows()[0]['status'],'needs_review')
            with self.assertRaises(ValueError): s.review('x','', 'reviewed')
            s.review('x','Выручка 25%', 'Число восстановлено')
            self.assertEqual(s.rows()[0]['status'],'approved')

    def test_lock_prevents_simultaneous_run_and_releases(self):
        with JobLock(self.root):
            with self.assertRaises(RuntimeError):
                with JobLock(self.root): pass
        with JobLock(self.root): pass

    def test_quality_catches_missing_numbers_english_and_editor_text(self):
        self.assertIn('numbers_changed', assess('Revenue grew 25% in 2025.', 'Выручка выросла в 2025 году.'))
        self.assertIn('empty', assess('Revenue grew.', ''))
        self.assertIn('editor_comment', assess('Revenue grew.', "Okay, here's a revised translation. Выручка выросла."))
        self.assertIn('mostly_english', assess('Revenue grew.', 'Revenue increased a lot.'))
        self.assertNotIn('numbers_changed', assess('Cost 1.8 billion in 2025.', 'Стоимость 1,8 миллиарда в 2025 году.'))

    def test_invalid_glossary_is_not_silent_and_context_filters_senses(self):
        with self.assertRaises(FileNotFoundError): load_glossary(self.root/'missing.json')
        f=self.root/'g.json'; f.write_text('[1]',encoding='utf8')
        with self.assertRaises(ValueError): load_glossary(f)
        entries=[{'source':'backlog','target':'бэклог','context':'product'}, {'source':'backlog','target':'задолженность','context':'finance'}]
        chosen=relevant_terms('The backlog is large.', 'product management', entries)
        self.assertEqual([e['target'] for e in chosen],['бэклог'])


if __name__ == '__main__': unittest.main()
