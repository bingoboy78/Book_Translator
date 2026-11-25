import sys,tempfile,unittest,json
from pathlib import Path
HERE=Path(__file__).resolve().parent
from fixtures import make_pdf
from booktranslate.pipeline import prepare
from booktranslate.store import Store
from booktranslate.export import export_job
from booktranslate.integrity import verify_output
import pymupdf

class PdfVerificationTests(unittest.TestCase):
    def ready(self):
        temp=tempfile.TemporaryDirectory(dir=HERE);self.addCleanup(temp.cleanup)
        root=Path(temp.name);source=root/'source.pdf';make_pdf(source);job=root/'job';prepare(source,job)
        with Store.open(job) as s:
            for row in s.rows():s.save_result(row['id'],'Русский перевод '+row['source'],[],{})
        return root,job

    def test_discretionary_soft_hyphen_is_formatting_but_letters_are_required(self):
        root,job=self.ready()
        with Store.open(job) as s:
            first=s.rows()[0]['id'];s.save_result(first,'Гипер\u00adпараметры сохраняются без пропусков.',[],{})
        out=root/'soft.pdf';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['source_assets_verified'])

    def test_uri_annotation_trailing_cr_is_whitespace_but_target_changes_fail(self):
        root,job=self.ready()
        with Store.open(job) as s:
            doc=s.meta('document')
            for page in doc['pages']:
                for link in page['links']:
                    if link['kind']=='uri':link['uri']+='\r'
            with s.db:s.set_meta('document',doc)
        out=root/'uri.pdf';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['links_and_navigation_verified'])
        damaged=root/'changed-uri.pdf'
        with pymupdf.open(out) as pdf:
            for page in pdf:
                for link in page.get_links():
                    if link['kind']==pymupdf.LINK_URI:
                        link['uri']='https://example.com/changed';page.update_link(link)
            pdf.save(damaged)
        with self.assertRaisesRegex(ValueError,'PDF output link missing'):verify_output(job,damaged)

    def table(self):
        root,job=self.ready()
        with Store.open(job) as s:
            doc=s.meta('document');table=next(n for n in doc['nodes'] if n['kind']=='table')
            ids=[bid for row in table['cells'] for cell in row for bid in cell]
            self.assertEqual(len(ids),4)
            a=' '.join(f'Маркер{i:03d} точно сохранён.' for i in range(180))
            b=' '.join(f'Соседний{i:03d} тоже присутствует.' for i in range(180))
            for bid,text in zip(ids,['Первый столбец','Второй столбец',a,b]):s.save_result(bid,text,[],{})
            with s.db:s.set_meta('document',doc)
        out=root/'table.pdf';export_job(job,out,allow_review=True)
        return root,job,out

    def test_table_cell_split_across_pages_and_repeated_header_keeps_all_text(self):
        root,job,out=self.table()
        with pymupdf.open(out) as pdf:self.assertGreater(len(pdf),2)
        self.assertTrue(verify_output(job,out)['source_assets_verified'])

    def test_missing_cell_word_cannot_be_borrowed_from_another_column(self):
        root,job,out=self.table();damaged=root/'damaged.pdf'
        with pymupdf.open(out) as pdf:
            removed=False
            for page in pdf:
                for box in page.search_for('Маркер100'):
                    if box.x0<page.rect.width/2:
                        page.add_redact_annot(box);page.apply_redactions();removed=True;break
                if removed:break
            self.assertTrue(removed)
            pdf[-1].insert_text((330,770),'Маркер100',fontname='Borrow',
                fontfile=str(HERE.parent/'fonts/DejaVuSans.ttf'),fontsize=8)
            self.assertTrue(pdf[-1].search_for('Маркер100'))
            pdf.save(damaged)
        with self.assertRaisesRegex(ValueError,'PDF text missing'):verify_output(job,damaged)

if __name__=='__main__':unittest.main()
