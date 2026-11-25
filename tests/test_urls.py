import json,re,unittest
from unittest.mock import patch
from booktranslate.model import Config
from booktranslate.units import UnitModel,InvalidCandidate
from booktranslate.translation import Ollama
from booktranslate.quality import assess,relevant_terms


class UrlTests(unittest.TestCase):
    url='https://example.com/machine-learning/precision?mode=training&n=25#section'

    def unit(self):return {'id':'u','context':'Book paragraph','parts':[{'id':'b1','source':'Read '+self.url+' for details.'}]}

    def response(self,path,payload):
        data=json.loads(payload['messages'][0]['content'].rsplit('\n',1)[-1])
        self.assertNotIn(self.url,data['source_parts'][0]['source'])
        parts=[{'id':p['id'],'text':'Перевод '+p['source'].replace('machine-learning','машинное-обучение')} for p in data['source_parts']]
        return {'done':True,'done_reason':'stop','message':{'content':json.dumps({'parts':parts,'issues':[]})}}

    def test_structured_translation_review_and_proofreading_restore_inline_urls(self):
        model=UnitModel(Config());unit=self.unit();candidate={'b1':'Читайте '+self.url+' подробнее.'}
        with patch.object(model.ollama,'request',side_effect=self.response):
            for call in (lambda:model.translate(unit,{},[]),lambda:model.review(unit,candidate,{},[]),lambda:model.proofread(unit,candidate,{},[])):
                text,issues=call();self.assertIn(self.url,text['b1'])

    def test_plain_translation_restores_url_from_source(self):
        model=Ollama(Config())
        def response(path,payload):
            source=payload['messages'][0]['content'].rsplit('\n\n\n',1)[-1]
            self.assertNotIn(self.url,source)
            return {'done':True,'done_reason':'stop','message':{'content':'Перевод '+source.replace('machine-learning','машинное-обучение')}}
        with patch.object(model,'request',side_effect=response):text,_=model.translate('Read '+self.url)
        self.assertIn(self.url,text)

    def test_missing_url_marker_is_rejected(self):
        model=UnitModel(Config())
        def response(path,payload):
            data=json.loads(payload['messages'][0]['content'].rsplit('\n',1)[-1])
            source=data['source_parts'][0]['source']
            return {'done':True,'done_reason':'stop','message':{'content':json.dumps({'parts':[{'id':'b1','text':'Перевод '+re.sub(r'ZXU[A-F0-9]{8}X\d+UXZ','',source)}],'issues':[]})}}
        with patch.object(model.ollama,'request',side_effect=response):
            with self.assertRaises(InvalidCandidate):model._generate(self.unit(),{},[])

    def test_uppercase_url_only_does_not_call_model(self):
        model=UnitModel(Config())
        with patch.object(model.ollama,'request',side_effect=AssertionError('No inference for URL')):
            text,_=model.translate({'id':'u','context':'','parts':[{'id':'b1','source':'HTTPS://Example.com/English-Path'}]}, {},[])
        self.assertEqual(text['b1'],'HTTPS://Example.com/English-Path')

    def test_url_words_are_not_glossary_or_english_prose(self):
        source='Read '+self.url;target='Читайте '+self.url
        self.assertNotIn('mostly_english',assess(source,target))
        self.assertFalse(relevant_terms(source,'classification',[{'source':'precision','target':'точность'}]))
        self.assertIn('links_changed',assess(source,target+' '+self.url))

    def test_pdf_annotation_protects_wrapped_url_across_saved_parts(self):
        from booktranslate.urls import url_ranges_for_store
        rows=[{'id':'a','source':'Read https://example.com/machine-'}, {'id':'b','source':'learning/precision for details.'}]
        class Store:
            def rows(self):return rows
            def meta(self,key):return {'format':'pdf','pages':[{'links':[{'kind':'uri','uri':'https://example.com/machine-learning/precision'}]}]}
        ranges=url_ranges_for_store(Store());model=UnitModel(Config(),url_ranges=ranges)
        unit={'id':'u','context':'','parts':rows}
        with patch.object(model.ollama,'request',side_effect=self.response):text,_=model.translate(unit,{},[])
        self.assertIn('https://example.com/machine-',text['a'])
        self.assertIn('learning/precision',text['b'])

    def test_added_url_and_repeated_marker_are_rejected(self):
        from booktranslate.urls import URLProtection
        shield=URLProtection('Read '+self.url)
        with self.assertRaises(ValueError):shield.restore(shield.masked+' https://other.example/bad')
        with self.assertRaises(ValueError):shield.restore(shield.masked+' '+next(iter(shield.values)))

    def test_reordered_valid_candidate_urls_keep_their_own_targets(self):
        from booktranslate.urls import URLProtection
        source='Cats: https://example.com/cats and dogs: https://example.com/dogs'
        candidate='Для собак: https://example.com/dogs и для кошек: https://example.com/cats'
        shield=URLProtection(source)
        self.assertEqual(shield.restore(shield.candidate(candidate)),candidate)

    def test_unchanged_wrapped_candidate_keeps_complete_url(self):
        from booktranslate.urls import URLProtection
        value='https://example.com/machine-\nlearning'
        source='Read '+value+' for details.';candidate='Читайте '+value+' подробнее.'
        shield=URLProtection(source,[(5,5+len(value))])
        self.assertEqual(shield.restore(shield.candidate(candidate)),candidate)

    def test_dropcap_fragment_fallback_keeps_wrapped_url(self):
        from booktranslate.urls import url_ranges_for_store
        url='https://example.com/machine-learning'
        wrapped='https://example.com/machine-\nlearning'
        rows=[{'id':'a','source':'H'},{'id':'b','source':'ere is '+wrapped+' for details.'}]
        class Store:
            def rows(self):return rows
            def meta(self,key):return {'format':'pdf','pages':[{'links':[{'kind':'uri','uri':url}]}]}
        model=UnitModel(Config(),url_ranges=url_ranges_for_store(Store()))
        unit={'id':'u','context':'','parts':rows,'dropcap':['a','b']}
        def plain(source,*args,**kwargs):
            self.assertNotIn('learning',source)
            return 'Перевод '+source,{}
        with patch.object(model.ollama,'request',return_value={'done':True,'done_reason':'length'}),patch.object(model.ollama,'translate',side_effect=plain):
            text,_=model.translate(unit,{},[])
        self.assertIn(wrapped,text['a']+text['b'])

    def test_legacy_pipeline_protects_url_continuation_blocks(self):
        from pathlib import Path
        import tempfile
        from booktranslate.model import Block
        from booktranslate.store import Store
        from booktranslate.pipeline import run_job
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as folder:
            root=Path(folder);source=root/'source.pdf';source.write_bytes(b'original');job=root/'job'
            doc={'format':'pdf','flags':[],'pages':[{'page':1,'links':[{'kind':'uri','uri':'https://example.com/machine-learning'}]}]}
            with Store.create(job,source,Config(),doc,[Block('a','Read https://example.com/machine-','text','p1'),Block('b','learning for details.','text','p1')]):pass
            class Fake:
                def identity(self,model):return 'fake'
                def translate(self,text,*args):return 'Перевод '+text.replace('learning','обучение'),{}
            run_job(job,client=Fake())
            with Store.open(job) as s:
                self.assertIn('learning',s.rows()[1]['translation'])


if __name__=='__main__':unittest.main()
