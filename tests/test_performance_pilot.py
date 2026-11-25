import sys,unittest
import json,tempfile,time
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'validation'))


class PerformancePilotTests(unittest.TestCase):
    def test_json_url_ranges_are_restored_to_production_tuple_pairs(self):
        import performance_pilot as pilot
        from booktranslate.model import Config
        source='See https://example.com/book.'
        ranges=json.loads(json.dumps({'a':[(4,len(source))]}))
        model=pilot.MeteredModel(Config(),ranges,'baseline','translate',{'index':0,'units':[]},time.monotonic()+30)
        shield=model.url_protection({'id':'a','source':source})
        self.assertEqual(shield.restore(shield.masked),source)

    def test_packet_preserves_ids_and_paragraph_identity(self):
        from performance_pilot import packet
        units=[{'id':'u1','location':'p5','context':'first','parts':[{'id':'a','source':'First sentence.'}]},
               {'id':'u2','location':'p5','context':'second','parts':[{'id':'b','source':'Another sentence.'}]}]
        result=packet(units)
        self.assertEqual([p['id'] for p in result['parts']],['a','b'])
        self.assertEqual([p['paragraph_id'] for p in result['parts']],['u1','u2'])
        self.assertEqual([p['source'] for p in result['parts']],['First sentence.','Another sentence.'])

    def test_packet_refuses_cross_page_and_dropcap(self):
        from performance_pilot import packet
        unit={'id':'u','location':'p1','context':'','parts':[{'id':'a','source':'Words'}]}
        with self.assertRaises(ValueError):packet([unit,dict(unit,id='v',location='p2')])
        with self.assertRaises(ValueError):packet([dict(unit,dropcap=['a','b'])])

    def test_batch_prompt_describes_independent_fragments(self):
        from performance_pilot import batch_prompt
        original='The parts are consecutive fragments of ONE paragraph, not separate dictionary requests. Read the complete paragraph before allocating its translation to the matching parts; preserve emphasis and reference locations. \n{"source_parts":[]}'
        result=batch_prompt(original)
        self.assertNotIn('ONE paragraph',result)
        self.assertIn('paragraph_id',result)
        self.assertEqual(result.rsplit('\n',1)[-1],'{"source_parts":[]}')

    def test_native_fallback_bypasses_structured_batch_prompt_adapter(self):
        import performance_pilot as pilot
        from booktranslate.model import Config
        units=[{'id':'u'+str(i),'location':'p1','context':'','parts':[{'id':'b'+str(i),'source':'A short sentence.'}]} for i in range(2)]
        calls=[]
        def respond(path,payload):
            calls.append(payload)
            if 'format' in payload:return {'done':True,'done_reason':'length'}
            return {'done':True,'done_reason':'stop','message':{'content':'Короткое предложение.'}}
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as folder,patch.object(pilot,'FOLDER',Path(folder)),patch('booktranslate.translation.Ollama.request',side_effect=respond):
            model=pilot.MeteredModel(Config(),{},'packet','translate',{'index':0,'units':units},time.monotonic()+30)
            texts,_=model.translate(pilot.packet(units),{},[])
            self.assertEqual(set(texts),{'b0','b1'})
            self.assertTrue(any('format' not in call for call in calls))
            self.assertEqual(len(model.measurements),len(calls))
