import tempfile
import unittest
from pathlib import Path
from fixtures import make_pdf, make_epub
try:
    from booktranslate.documents import extract
    from booktranslate.model import Config
    READY=True
except ImportError: READY=False


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(READY,'Document extractor not implemented')
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.job=self.root/'job';self.job.mkdir()

    def test_pdf_preserves_table_graphics_links_and_page_reference(self):
        f=self.root/'source.pdf';make_pdf(f)
        doc,blocks=extract(f,self.job,Config())
        self.assertTrue(any(n['kind']=='table' for n in doc['nodes']))
        self.assertTrue(any(n['kind']=='image' for n in doc['nodes']))
        self.assertEqual(doc['pages'][0]['links'][0]['uri'],'https://example.com/evidence')
        self.assertTrue((self.job/doc['pages'][0]['preview']).is_file())
        self.assertIn('Revenue', ' '.join(b.text for b in blocks))
        self.assertEqual(len({b.id for b in blocks}),len(blocks))

    def test_scan_is_retained_and_flagged_instead_of_silently_skipped(self):
        f=self.root/'scan.pdf';make_pdf(f,scan=True)
        doc,blocks=extract(f,self.job,Config())
        self.assertIn('ocr_required',doc['pages'][0]['flags'])
        self.assertTrue(any(n['kind']=='image' for n in doc['nodes']))

    def test_incomplete_detected_table_preserves_all_columns_as_text(self):
        import pymupdf as fitz
        from types import SimpleNamespace
        from unittest.mock import patch
        from booktranslate.workflow import check_source_coverage
        f=self.root/'incomplete-table.pdf'
        with fitz.open() as pdf:
            p=pdf.new_page(width=550,height=400)
            for y in (120,150,240):p.draw_line((40,y),(490,y))
            for x in (40,490):p.draw_line((x,120),(x,150))
            for x in (190,340):p.draw_line((x,120),(x,240))
            for x,text in ((48,'Feature'),(198,'Human strength'),(348,'AI strength')):p.insert_text((x,140),text)
            for x,text in ((48,'Miro AI'),(198,'Creative input'),(348,'Generates content drafts')):p.insert_text((x,175),text)
            pdf.save(f)
        # The real failing book has a full table bbox but missing outer cells.
        # Keep the PDF real and reproduce only the detector's incomplete geometry.
        bad=SimpleNamespace(bbox=(40,120,490,240),row_count=2,col_count=3,
            rows=[SimpleNamespace(cells=[(40,120,190,150),(190,120,340,150),(340,120,490,150)]),
                  SimpleNamespace(cells=[None,(190,150,340,240),None])],
            extract=lambda:[['Feature','Human strength','AI strength'],[None,'Creative input',None]])
        with patch.object(fitz.Page,'find_tables',return_value=SimpleNamespace(tables=[bad])):
            doc,blocks=extract(f,self.job,Config())
        text=' '.join(b.text for b in blocks)
        self.assertIn('Miro AI',text);self.assertIn('Generates content drafts',text)
        check_source_coverage(doc)
        self.assertIn('table_detection_failed',doc['pages'][0]['flags'])

    def test_cell_words_use_native_text_when_table_extractor_fragments_them(self):
        import pymupdf as fitz
        import pymupdf.table
        from unittest.mock import patch
        from booktranslate.workflow import check_source_coverage
        f=self.root/'source.pdf';make_pdf(f)
        original=pymupdf.table.Table.extract
        def fragmented(table,*args,**kwargs):
            data=original(table,*args,**kwargs)
            return [[(value.replace('Revenue','Rev\nenue') if value else value) for value in row] for row in data]
        with patch.object(pymupdf.table.Table,'extract',fragmented):doc,blocks=extract(f,self.job,Config())
        self.assertTrue(any(n['kind']=='table' for n in doc['nodes']))
        self.assertIn('Revenue',[b.text for b in blocks if b.kind=='table_cell'])
        check_source_coverage(doc)

    def test_table_bbox_cannot_cut_off_trailing_formula_operator(self):
        import pymupdf as fitz
        from types import SimpleNamespace
        from unittest.mock import patch
        from booktranslate.workflow import check_source_coverage
        f=self.root/'boundary.pdf'
        with fitz.open() as pdf:
            p=pdf.new_page(width=400,height=300)
            for x,y,text in ((48,140,'Left'),(140,140,'Value +'),(48,170,'Row'),(130,170,'10')):p.insert_text((x,y),text)
            pdf.save(f)
        table=SimpleNamespace(bbox=(40,120,170,180),row_count=2,col_count=2,
            rows=[SimpleNamespace(cells=[(40,120,115,150),(115,120,170,150)]),
                  SimpleNamespace(cells=[(40,150,115,180),(115,150,170,180)])],
            extract=lambda:[['Left','Value'],['Row','10']])
        with patch.object(fitz.Page,'find_tables',return_value=SimpleNamespace(tables=[table])):
            doc,blocks=extract(f,self.job,Config())
        self.assertIn('Value +',' '.join(b.text for b in blocks))
        check_source_coverage(doc)

    def test_structured_loss_of_math_operator_is_detected(self):
        import pymupdf as fitz
        from unittest.mock import patch
        f=self.root/'formula.pdf'
        with fitz.open() as pdf:
            pdf.new_page().insert_text((40,80),'Value + 10')
            pdf.save(f)
        original=fitz.Page.get_text
        def omit_operator(page,option='text',*args,**kwargs):
            value=original(page,option,*args,**kwargs)
            if option=='dict':
                for b in value['blocks']:
                    for line in b.get('lines',[]):
                        for span in line['spans']:span['text']=span['text'].replace('+','')
            return value
        with patch.object(fitz.Page,'get_text',omit_operator):doc,_=extract(f,self.job,Config())
        self.assertIn('extraction_text_mismatch',doc['pages'][0]['flags'])

    def test_sorted_plain_text_word_joining_is_not_a_false_loss(self):
        import pymupdf as fitz
        from unittest.mock import patch
        f=self.root/'source.pdf';make_pdf(f)
        original=fitz.Page.get_text
        def get_text(page,option='text',*args,**kwargs):
            value=original(page,option,*args,**kwargs)
            if option=='text' and kwargs.get('sort'):return value.replace('Product discovery','Productdiscovery')
            return value
        with patch.object(fitz.Page,'get_text',get_text):doc,blocks=extract(f,self.job,Config())
        self.assertNotIn('extraction_text_mismatch',doc['pages'][0]['flags'])
        self.assertIn('Product discovery',' '.join(b.text for b in blocks))

    def test_true_structured_text_loss_is_still_detected(self):
        import pymupdf as fitz
        from unittest.mock import patch
        f=self.root/'source.pdf';make_pdf(f)
        original=fitz.Page.get_text
        def get_text(page,option='text',*args,**kwargs):
            value=original(page,option,*args,**kwargs)
            if option=='dict':value['blocks']=[b for b in value['blocks'] if b.get('type')!=0 or not any('Product discovery' in sp['text'] for ln in b['lines'] for sp in ln['spans'])]
            return value
        with patch.object(fitz.Page,'get_text',get_text):doc,_=extract(f,self.job,Config())
        self.assertIn('extraction_text_mismatch',doc['pages'][0]['flags'])

    def test_windows_ocr_fallback_recovers_raster_text_without_tesseract(self):
        from unittest.mock import patch
        import pymupdf as fitz
        f=self.root/'scan.pdf';make_pdf(f,scan=True)
        answer={'width':1278,'height':1662,'lines':[{'text':'Revenue grows by 25%.','bbox':[40,40,400,65]}]}
        with patch.object(fitz.Page,'get_textpage_ocr',side_effect=RuntimeError('No tessdata')),patch('booktranslate.windows_ocr.recognize',return_value=answer):
            doc,blocks=extract(f,self.job,Config(ocr=True))
        self.assertIn('Revenue grows by 25%.',' '.join(b.text for b in blocks))
        self.assertIn('ocr_review',doc['pages'][0]['flags'])
        self.assertNotIn('ocr_unavailable',doc['pages'][0]['flags'])
        self.assertEqual(doc['pages'][0]['ocr_engine'],'windows')

    def test_failed_or_empty_ocr_does_not_silently_publish_a_scan(self):
        from unittest.mock import patch
        import pymupdf as fitz
        f=self.root/'scan.pdf';make_pdf(f,scan=True)
        with patch.object(fitz.Page,'get_textpage_ocr',side_effect=RuntimeError('No tessdata')),patch('booktranslate.windows_ocr.recognize',return_value={'width':100,'height':100,'lines':[]}):
            doc,_=extract(f,self.job,Config(ocr=True))
        self.assertIn('ocr_unavailable',doc['pages'][0]['flags'])

    def test_epub_has_inline_slots_and_original_resources(self):
        f=self.root/'book.epub';make_epub(f)
        doc,blocks=extract(f,self.job,Config())
        self.assertEqual(doc['format'],'epub')
        self.assertIn('outcomes',[b.text for b in blocks])
        self.assertIn('Growth diagram',[b.text for b in blocks])
        self.assertTrue(any(n.get('field')=='tail' for n in doc['nodes']))
        self.assertTrue((self.job/'source.epub').is_file())

    def test_epub_zip_traversal_rejected(self):
        f=self.root/'bad.epub';make_epub(f,unsafe=True)
        with self.assertRaises(ValueError): extract(f,self.job,Config())

    def test_entities_rejected_early(self):
        from booktranslate.epub import parse_xml
        with self.assertRaisesRegex(ValueError,'entities'):
            parse_xml(b'<!DOCTYPE html [<!ENTITY company "Business Corp">]><html>&company;</html>')

    def test_selected_pages_retain_original_page_count(self):
        import pymupdf as fitz
        f=self.root/'three.pdf'
        with fitz.open() as d:
            for _ in range(3):d.new_page().insert_text((30,30),'Text')
            d.save(f)
        doc,_=extract(f,self.job,Config(),pages=[0])
        self.assertEqual(doc['source_pages'],3)

    def test_justified_split_words_join_horizontally_without_joining_columns(self):
        from booktranslate.pdf_paragraphs import reconstruct
        words=[
            {'kind':'text','text':'LangChain','bbox':[77.0,228.0,161.2,245.5],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'LangChain','bbox':[77.0,228.0,161.2,245.5],'font':'DejaVuSans','size':15.0}]},
            {'kind':'text','text':'provides','bbox':[175.1,228.0,244.0,245.5],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'provides','bbox':[175.1,228.0,244.0,245.5],'font':'DejaVuSans','size':15.0}]},
            {'kind':'text','text':'multiple','bbox':[258.0,228.0,324.0,245.5],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'multiple','bbox':[258.0,228.0,324.0,245.5],'font':'DejaVuSans','size':15.0}]},
            {'kind':'text','text':'interfaces.','bbox':[338.0,228.0,420.0,245.5],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'interfaces.','bbox':[338.0,228.0,420.0,245.5],'font':'DejaVuSans','size':15.0}]},
        ]
        joined=reconstruct(words)
        self.assertEqual(len(joined),1)
        self.assertEqual(joined[0]['text'],'LangChain provides multiple interfaces.')
        columns=[
            {'kind':'text','text':'Left col line 1\nLeft col line 2','bbox':[40.0,100.0,240.0,130.0],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'Left col line 1','bbox':[40.0,100.0,240.0,112.0],'font':'DejaVuSans','size':10.0},
                      {'text':'Left col line 2','bbox':[40.0,118.0,240.0,130.0],'font':'DejaVuSans','size':10.0}]},
            {'kind':'text','text':'Right col','bbox':[265.0,118.0,350.0,130.0],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'Right col','bbox':[265.0,118.0,350.0,130.0],'font':'DejaVuSans','size':10.0}]},
        ]
        separate=reconstruct(columns)
        self.assertEqual(len(separate),2)

    def test_wide_justified_gap_and_trailing_inline_mono_join(self):
        from booktranslate.pdf_paragraphs import reconstruct
        wide=[
            {'kind':'text','text':'capabilities','bbox':[77.0,90.3,160.0,105.3],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'capabilities','bbox':[77.0,90.3,160.0,105.3],'font':'Georgia','size':15.0}]},
            {'kind':'text','text':'in','bbox':[185.1,90.3,200.0,105.3],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'in','bbox':[185.1,90.3,200.0,105.3],'font':'Georgia','size':15.0}]},
            {'kind':'text','text':'complex','bbox':[225.1,90.3,285.0,105.3],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'complex','bbox':[225.1,90.3,285.0,105.3],'font':'Georgia','size':15.0}]},
        ]
        self.assertEqual([x['text'] for x in reconstruct(wide)],['capabilities in complex'])
        inline_code=[
            {'kind':'text','text':'2. Activate the virtual environment:','bbox':[77.0,624.9,473.0,639.9],'callout':False,'mono':False,'italic':False,
             'lines':[{'text':'2. Activate the virtual environment:','bbox':[77.0,624.9,473.0,639.9],'font':'Georgia','size':15.0}]},
            {'kind':'text','text':'source','bbox':[497.4,628.4,540.0,639.6],'callout':False,'mono':True,'italic':False,
             'lines':[{'text':'source','bbox':[497.4,628.4,540.0,639.6],'font':'Consolas','size':11.2}]},
        ]
        merged=reconstruct(inline_code)
        self.assertEqual(len(merged),1)
        self.assertEqual(merged[0]['text'],'2. Activate the virtual environment: source')
        self.assertFalse(merged[0]['mono'])


if __name__=='__main__':unittest.main()
