import tempfile,unittest
from pathlib import Path
import pymupdf
from booktranslate.documents import extract_pdf
from booktranslate.model import Config
from booktranslate.export import build_pdf
from booktranslate.store import Store
from booktranslate.pipeline import prepare


class PDFStructureTests(unittest.TestCase):
    def setUp(self):
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)

    def source(self):
        path=self.root/'source.pdf'
        with pymupdf.open() as doc:
            p=doc.new_page();p.insert_text((50,70),'Chapter One',fontsize=24,fontname='hebo')
            p=doc.new_page();p.insert_text((50,70),'First section',fontsize=12,fontname='hebo')
            p.insert_text((50,95),'Body words are here. '*4,fontsize=12)
            p=doc.new_page();p.insert_text((50,70),'Chapter Two',fontsize=24,fontname='hebo')
            p=doc.new_page();p.insert_text((50,70),'More body words. '*5,fontsize=12)
            doc.set_toc([[1,'Chapter One',1],[2,'First section',2],[1,'Chapter Two',3]])
            doc.save(path)
        return path

    def test_whole_book_style_keeps_title_only_page_and_bold_subheading(self):
        source=self.source();job=self.root/'extracted';job.mkdir()
        doc,blocks=extract_pdf(source,job,Config());by_id={b.id:b.text for b in blocks}
        heading={' '.join(by_id[i] for i in n['ids']):n for n in doc['nodes'] if n['kind']=='heading'}
        self.assertIn('Chapter One',heading)
        self.assertIn('First section',heading)
        self.assertEqual(heading['First section']['heading_level'],2)

    def test_default_export_uses_chapters_not_source_page_labels(self):
        source=self.source();job=self.root/'job';prepare(source,job,Config())
        with Store.open(job) as s:
            for r in s.rows():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            rows={r['id']:r for r in s.rows()}
            build_pdf(s,self.root/'reader.pdf',rows,{'state':'requires_review'})
        with pymupdf.open(self.root/'reader.pdf') as pdf:
            text=''.join(p.get_text() for p in pdf)
            self.assertNotIn('Страница источника',text)
            self.assertNotIn('Навигация по страницам',text)
            toc=pdf.get_toc()
            self.assertIn([1,'Перевод Chapter One'],[row[:2] for row in toc])
            self.assertIn([2,'Перевод First section'],[row[:2] for row in toc])
            self.assertLess(len(pdf),7)

    def test_internal_link_targets_the_chapter_after_its_page_break(self):
        source=self.source()
        with pymupdf.open(source) as pdf:
            pdf[0].insert_link({'kind':pymupdf.LINK_GOTO,'from':pymupdf.Rect(20,20,40,40),'page':2})
            pdf.saveIncr()
        job=self.root/'job';prepare(source,job,Config())
        with Store.open(job) as s:
            for r in s.rows():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            build_pdf(s,self.root/'reader.pdf',{r['id']:r for r in s.rows()},{'state':'complete'})
        with pymupdf.open(self.root/'reader.pdf') as pdf:
            target=next(row[2]-1 for row in pdf.get_toc() if row[1]=='Перевод Chapter Two')
            found=[]
            for page in pdf:
                for rect in page.search_for('Перейти по ссылке'):
                    for link in page.get_links():
                        if pymupdf.Rect(link['from']).intersects(rect):
                            if link['kind']==pymupdf.LINK_GOTO:found.append(link['page'])
                            elif link['kind']==pymupdf.LINK_NAMED and str(link.get('page','')).isdigit():found.append(int(link['page'])-1)
            self.assertIn(target,found)

    def test_heading_style_accepts_hebrew_letters(self):
        from booktranslate.pdf_structure import BookStyle
        with pymupdf.open(self.source()) as pdf:
            style=BookStyle(pdf)
            self.assertEqual(style.level('פרק ראשון',[{'text':'פרק ראשון','size':24,'font':'Bold','flags':16}]),1)

    def test_orthogonal_vector_diagram_survives_without_full_page_snapshot(self):
        from booktranslate.pdf_structure import figure_regions
        with pymupdf.open() as pdf:
            page=pdf.new_page();page.draw_rect((40,100,140,160));page.draw_rect((220,100,320,160))
            page.draw_line((140,130),(220,130));page.insert_text((50,130),'Input');page.insert_text((230,130),'Output')
            regions=figure_regions(page)
            self.assertEqual(len(regions),1)
            self.assertTrue(regions[0].contains(pymupdf.Rect(40,100,320,160)))

    def test_diagram_absorbs_internal_labels_excludes_caption_and_avoids_false_table(self):
        path=self.root/'diagram_with_labels.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=500,height=600)
            # Diagram boxes + arrows with >60 words inside, mimicking Figure 1.3 / 2.3
            p.draw_rect((60,80,180,140));p.draw_rect((260,80,380,140))
            p.draw_line((180,110),(260,110));p.draw_line((254,107),(260,110))
            p.insert_text((70,112),' '.join(f'NodeA{i}' for i in range(35)),fontsize=7)
            p.insert_text((270,112),' '.join(f'NodeB{i}' for i in range(35)),fontsize=7)
            p.insert_text((60,175),'Figure 1.3 Architecture diagram with many internal labels',fontsize=10)
            p.insert_text((60,210),'Regular body paragraph continues below the diagram.',fontsize=11)
            pdf.save(path)
        job=self.root/'diag_job';job.mkdir()
        doc,blocks=extract_pdf(path,job,Config())
        by_id={b.id:b.text for b in blocks}
        figs=[n for n in doc['nodes'] if n['kind']=='image' and n.get('role')=='figure']
        self.assertEqual(len(figs),1)
        self.assertNotIn('extraction_text_mismatch',doc['pages'][0]['flags'])
        self.assertFalse(any('NodeA0' in b.text for b in blocks))
        self.assertTrue(any(n['kind']=='caption' and 'Figure 1.3' in by_id[n['ids'][0]] for n in doc['nodes']))
        self.assertTrue(any('Regular body paragraph' in b.text for b in blocks))

    def test_running_headers_and_page_numbers_excluded_and_table_proportions_saved(self):
        path=self.root/'headers_and_table.pdf'
        with pymupdf.open() as pdf:
            for i in range(6):
                p=pdf.new_page(width=500,height=700)
                p.insert_text((40,35),f'Chapter 1 Running Header',fontsize=9)
                p.insert_text((450,670),str(i+1),fontsize=9)
                p.insert_text((40,120),f'Body text on page {i+1} with enough prose words.',fontsize=11)
                if i==0:
                    # 2x2 table with unequal column widths (100pt vs 300pt)
                    for y in (200,235,270):p.draw_line((40,y),(440,y))
                    for x in (40,140,440):p.draw_line((x,200),(x,270))
                    p.insert_text((48,220),'ColA');p.insert_text((150,220),'Wide Description Column')
                    p.insert_text((48,255),'10');p.insert_text((150,255),'Detailed text entry here')
            pdf.save(path)
        job=self.root/'hdr_job';job.mkdir()
        doc,blocks=extract_pdf(path,job,Config())
        all_text=' '.join(b.text for b in blocks)
        self.assertNotIn('Running Header',all_text)
        tables=[n for n in doc['nodes'] if n['kind']=='table']
        self.assertEqual(len(tables),1)
        self.assertEqual(len(tables[0]['col_ratios']),2)
        self.assertLess(tables[0]['col_ratios'][0],0.35)
        self.assertGreater(tables[0]['col_ratios'][1],0.65)
        # Table should not also be duplicated as a figure
        figs=[n for n in doc['nodes'] if n['kind']=='image' and n.get('role')=='figure']
        self.assertEqual(len(figs),0)
        self.assertFalse(any('extraction_text_mismatch' in p['flags'] for p in doc['pages']))

    def test_split_small_cap_spans_in_running_header_do_not_cause_mismatch(self):
        path=self.root/'smallcaps_header.pdf'
        with pymupdf.open() as pdf:
            for i in range(5):
                p=pdf.new_page(width=500,height=700)
                p.insert_text((180,32),'C',fontsize=10)
                p.insert_text((188,32),f'hapter 8 Fine-tuning',fontsize=8)
                p.insert_text((40,120),f'Body prose on page {i+1} continues cleanly.',fontsize=11)
            pdf.save(path)
        job=self.root/'sc_job';job.mkdir()
        doc,blocks=extract_pdf(path,job,Config())
        self.assertFalse(any('extraction_text_mismatch' in p['flags'] for p in doc['pages']))
        self.assertFalse(any('Fine-tuning' in b.text for b in blocks))

    def test_multi_band_shaded_callout_is_callout_text_not_figure_image(self):
        path=self.root/'callout_bands.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=500,height=650)
            p.draw_rect(pymupdf.Rect(60,80,440,108),color=(0.8,0.8,0.7),fill=(0.93,0.93,0.88))
            p.draw_rect(pymupdf.Rect(60,108,440,155),color=(0.8,0.8,0.7),fill=(0.95,0.95,0.90))
            p.insert_text((72,98),'Engineering corner: Advanced techniques',fontsize=10)
            p.insert_text((72,126),'Here are some advanced techniques to make fine-tuning accurate.',fontsize=10)
            p.insert_text((72,144),'Second line of the callout box continues here.',fontsize=10)
            pdf.save(path)
        job=self.root/'cb_job';job.mkdir()
        doc,blocks=extract_pdf(path,job,Config())
        figs=[n for n in doc['nodes'] if n['kind']=='image' and n.get('role')=='figure']
        self.assertEqual(len(figs),0)
        self.assertTrue(any(b.meta.get('callout') for b in blocks))
        self.assertTrue(any('Engineering corner' in b.text for b in blocks))
