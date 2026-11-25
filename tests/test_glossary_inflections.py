import json,unittest
from pathlib import Path
from booktranslate.quality import term_present,assess

CORPUS=Path(__file__).parent/'fixtures_glossary_inflections.json'


class GlossaryInflectionTests(unittest.TestCase):
    def test_independent_control_corpus(self):
        cases=json.loads(CORPUS.read_text('utf8'))
        self.assertGreaterEqual(len(cases),80)
        self.assertGreaterEqual(sum(not c['expected'] for c in cases),25)
        for case in cases:
            with self.subTest(id=case['id'],term=case['term'],text=case['text']):
                self.assertEqual(term_present(case['term'],case['text']),case['expected'])

    def test_literal_numbers_cannot_impersonate_word_families(self):
        for term,text in [('модель','0'),('продукт','7'),('требование','8'),('модель данных','0 3')]:
            with self.subTest(term=term):self.assertFalse(term_present(term,text))
        self.assertTrue(term_present('0','0'))

    def test_declension_fix_never_clears_changed_number_url_or_reference(self):
        terms=[{'source':'clustering','target':'кластеризация'}]
        source='Use clustering on 25 samples. https://example.com/a [1]'
        target='Используйте кластеризацию на 26 примерах. https://example.com/b [2]'
        flags=assess(source,target,terms)
        self.assertNotIn('glossary:clustering',flags)
        self.assertTrue({'numbers_changed','links_changed','reference_markers_changed'}.issubset(flags))

    def test_one_word_in_multiword_term_cannot_hide_a_wrong_other_word(self):
        self.assertFalse(term_present('большая языковая модель','Работа больших графических моделей.'))
        self.assertFalse(term_present('точность положительных предсказаний','Доля правильных предсказаний.'))
        self.assertFalse(term_present('обучение с учителем','Качество обучения без учителя.'))

    def test_scale_device_is_not_the_model_weight_lexeme(self):
        self.assertFalse(term_present('вес модели','Использовали весы модели X.'))
        self.assertTrue(term_present('веса модели','Настройка весов модели.'))

    def test_workflow_does_not_repeat_correct_inflected_term(self):
        import tempfile,zipfile
        from unittest.mock import patch
        from fixtures import make_epub
        from booktranslate.workflow import workflow
        from booktranslate.store import Store
        class Model:
            def __init__(self):self.reviews=0;self.proofs=0;self.repairs=0
            def identity(self,model):return 'local-test-only'
            def translate(self,unit,profile,terms):
                return {p['id']:'Для кластеризации.' for p in unit['parts']},[]
            def review(self,unit,texts,profile,terms):
                self.reviews+=1;return texts,[]
            def proofread(self,unit,texts,profile,terms):
                self.proofs+=1;return texts,[]
            def repair(self,*args,**kwargs):
                self.repairs+=1;raise AssertionError('Correct inflection entered repair')
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            root=Path(tmp);source=root/'source.epub';make_epub(source)
            with zipfile.ZipFile(source) as z:data={n:z.read(n) for n in z.namelist()}
            data['OEBPS/chapter.xhtml']=b'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Use clustering.</p></body></html>'
            data['OEBPS/book.opf']=data['OEBPS/book.opf'].replace(b'Product Book',b'Clustering')
            with zipfile.ZipFile(source,'w') as z:
                for n,b in data.items():z.writestr(n,b)
            model=Model()
            with patch('booktranslate.workflow.load_glossary',return_value=[{'source':'clustering','target':'кластеризация'}]):
                result=workflow(source,root/'jobs',root/'out',client=model)
            with Store.open(result['job']) as s:
                count=s.db.execute('select count(*) from workflow_units').fetchone()[0]
                self.assertTrue(all(not r['flags'] for r in s.rows()))
            self.assertEqual(model.reviews,count)
            self.assertEqual(model.proofs,count)
            self.assertEqual(model.repairs,0)
            self.assertTrue(Path(result['output']).is_file())


if __name__=='__main__':unittest.main()
