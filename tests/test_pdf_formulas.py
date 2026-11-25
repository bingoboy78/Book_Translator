import json,tempfile,unittest
from pathlib import Path
import pymupdf
from fixtures import make_pdf
from booktranslate.pipeline import prepare,status
from booktranslate.store import Store
from booktranslate.export import build_pdf
from booktranslate.integrity import verify_output
from booktranslate.pdf_structure import presentation,image_pixmap


class FormulaPDFTests(unittest.TestCase):
    def ready(self):
        temp=tempfile.TemporaryDirectory(dir=Path(__file__).parent);self.addCleanup(temp.cleanup)
        root=Path(temp.name);source=root/'source.pdf';make_pdf(source)
        with pymupdf.open(source) as pdf:
            pdf[0].insert_text((40,450),'MSE = Σ (Y - Ŷ)² / n',fontname='Math',
                fontfile=str(Path(__file__).parent.parent/'fonts/DejaVuSans.ttf'),fontsize=10)
            pdf[0].insert_text((40,468),'Surrounding explanation must be translated.',fontsize=10)
            pdf.save(root/'math.pdf')
        job=root/'job';prepare(root/'math.pdf',job)
        with Store.open(job) as s:
            for r in s.rows():
                if 'MSE =' in r['source']:
                    # Simulate a legacy font mapping its hat to a private glyph.
                    source=r['source'].replace('Ŷ','Y\uf024')
                    s.db.execute('update blocks set source=? where id=?',(source,r['id']))
                    s.save_result(r['id'],source,[],{})
                    formula=r['id']
                else:s.save_result(r['id'],'Русский перевод '+r['source'],[],{})
            s.db.commit()
        return root,job,formula

    def test_private_math_glyph_is_preserved_as_source_formula_without_page_scan(self):
        root,job,bid=self.ready()
        with Store.open(job) as s:
            rows={r['id']:r for r in s.rows()};original=s.meta('document')
            doc=presentation(s,rows);formulas=[n for n in doc['nodes'] if n['kind']=='formula']
            self.assertEqual(len(formulas),1)
            self.assertEqual(formulas[0]['ids'],[bid])
            self.assertEqual(s.meta('document'),original)
            expected=image_pixmap(s,formulas[0])
            build_pdf(s,root/'out.pdf',rows,status(job),include_figures=False)
        result=verify_output(job,root/'out.pdf')
        self.assertEqual(result['verified_formula_blocks'],1)
        with pymupdf.open(root/'out.pdf') as pdf:
            images=[pymupdf.Pixmap(pdf,i['xref']).samples for p in pdf for i in p.get_image_info(xrefs=True)]
            self.assertEqual(images,[expected.samples])
            self.assertIn('Surrounding explanation',''.join(p.get_text() for p in pdf))

    def test_formula_image_cannot_be_removed_or_replaced_by_unrelated_picture(self):
        root,job,bid=self.ready()
        with Store.open(job) as s:
            build_pdf(s,root/'out.pdf',{r['id']:r for r in s.rows()},status(job))
        with pymupdf.open(root/'out.pdf') as pdf:
            for page in pdf:
                for info in page.get_image_info(xrefs=True):
                    if info['bbox'][1]>0:page.add_redact_annot(info['bbox'])
                page.apply_redactions()
            pdf.save(root/'damaged.pdf')
        with self.assertRaisesRegex(ValueError,'formula|image'):verify_output(job,root/'damaged.pdf')

    def test_private_glyph_in_prose_is_not_accepted_as_formula(self):
        root,job,bid=self.ready()
        with Store.open(job) as s:
            s.db.execute('update blocks set source=? where id=?',('Ordinary explanation with private glyph \uf024',bid));s.db.commit()
            doc=presentation(s,{r['id']:r for r in s.rows()})
            self.assertFalse(any(n['kind']=='formula' for n in doc['nodes']))
            build_pdf(s,root/'out.pdf',{r['id']:r for r in s.rows()},status(job))
        with self.assertRaisesRegex(ValueError,'PDF text missing'):verify_output(job,root/'out.pdf')

    def test_short_word_prose_cannot_be_substituted_with_source_image(self):
        from booktranslate.pdf_formulas import symbolic
        self.assertFalse(symbolic('This is a test \uf024'))
        self.assertFalse(symbolic('The sum is a value \uf024'))
        self.assertTrue(symbolic('MSE = 1\nY\nn\n(\n)\nYi\ni'))

    def test_crop_cannot_include_overlapping_table_prose(self):
        from booktranslate.pdf_formulas import preserve_formulas
        root,job,bid=self.ready()
        with Store.open(job) as s,pymupdf.open(job/'source.pdf') as pdf:
            rows={r['id']:r for r in s.rows()}
            rows['cell']={'source':'Table explanation','meta':{'bbox':[80,445,130,451]}}
            nodes=[{'kind':'text','ids':[bid],'page':1},
                   {'kind':'table','cells':[[['cell']]],'page':1}]
            self.assertFalse(any(n['kind']=='formula' for n in preserve_formulas(nodes,rows,pdf)))


if __name__=='__main__':unittest.main()
