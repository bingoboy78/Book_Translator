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
