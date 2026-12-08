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

    def test_proportional_merged_table_and_rich_styles_pass_verification(self):
        from booktranslate.model import Block
        temp=tempfile.TemporaryDirectory(dir=HERE);self.addCleanup(temp.cleanup)
        root=Path(temp.name);source=root/'source.pdf';make_pdf(source);job=root/'job';prepare(source,job)
        with Store.open(job) as s:
            doc=s.meta('document')
            for r in s.rows():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            # Upgrade table node to unequal proportions + merged header row, and style blocks
            table=next(n for n in doc['nodes'] if n['kind']=='table')
            table['col_ratios']=[0.2,0.4,0.4]
            table['cell_spans']=[[1,2],[1,1,1]]
            r0,r1=table['cells'][0],table['cells'][1]
            # Keep exact existing block IDs mapped cleanly across rows
            b_ids=[bid for row in table['cells'] for cell in row for bid in cell]
            table['cells']=[[b_ids[:1],b_ids[1:2]],[b_ids[2:3],b_ids[3:4],[]]]
            # Mark first text block italic to verify real Oblique font embedding
            for n in doc['nodes']:
                if n['kind']=='text' and n.get('ids'):
                    with s.db:
                        s.db.execute("UPDATE blocks SET meta=json_set(meta,'$.italic',1) WHERE id=?",(n['ids'][0],))
                    break
            with s.db:s.set_meta('document',doc)
        out=root/'styled.pdf';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['source_assets_verified'])
        with pymupdf.open(out) as pdf:
            fonts={f[3] for p in pdf for f in p.get_fonts()}
            self.assertTrue(any('Oblique' in f for f in fonts),fonts)

    def test_private_use_area_bullets_render_and_verify_cleanly(self):
        root,job=self.ready()
        with Store.open(job) as s:
            rows=s.rows()
            s.save_result(rows[0]['id'],'\uf0a1Часть 1: основы без пропусков.',[],{})
            s.save_result(rows[1]['id'],'\uf09a Глава 2: базовый цикл \uf0ae оценка \uf0ae оптимизация.',[],{})
        out=root/'pua.pdf';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['source_assets_verified'])
        with pymupdf.open(out) as pdf:
            rendered=''.join(p.get_text() for p in pdf)
            self.assertIn('• Часть 1',rendered)
            self.assertIn('• Глава 2: базовый цикл → оценка → оптимизация.',rendered)
            self.assertNotIn('\x00',rendered)

    def test_emoji_danda_non_http_uri_and_inline_link_heading_verify_cleanly(self):
        root,job=self.ready()
        with Store.open(job) as s:
            rows=s.rows();doc=s.meta('document')
            doc['pages'][0]['links'].append({'kind':'uri','uri':'clbr://internal.invalid/book/OEBPS/index.xhtml'})
            first_node=next(n for n in doc['nodes'] if n['kind']=='text' and n.get('ids'))
            first_node['kind']='heading';first_node['heading_level']=2;first_node['toc_include']=True
            h_id=first_node['ids'][0]
            with s.db:
                s.set_meta('document',doc)
                s.db.execute("UPDATE blocks SET meta=json_set(meta,'$.inline_links',json('[{\"id\":0,\"start\":0,\"end\":4,\"uri\":\"https://example.com\"}]')) WHERE id=?",(h_id,))
            s.save_result(h_id,'• [[l0]]Глава: [[/l0]] Основы.',[],{})
            s.save_result(rows[1]['id'],'\U0001f4a1 Совет: используйте метод .format()\u0964',[],{})
        out=root/'clean_unicode.pdf';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['links_and_navigation_verified'])
        with pymupdf.open(out) as pdf:
            rendered=''.join(p.get_text() for p in pdf)
            self.assertIn('★ Совет: используйте метод .format().',rendered)
            self.assertNotIn('\x00',rendered)

    def test_frontmatter_headings_do_not_split_pages_and_page_links_compact_cleanly(self):
        temp=tempfile.TemporaryDirectory(dir=HERE);self.addCleanup(temp.cleanup)
        root=Path(temp.name);source=root/'two.pdf';job=root/'job'
        with pymupdf.open() as d:
            p1=d.new_page();p1.insert_text((50,80),'Title Main',fontsize=20);p1.insert_text((50,120),'Author Name',fontsize=20)
            p2=d.new_page();p2.insert_text((50,80),'Chapter Body Text',fontsize=11)
            d.save(source)
        prepare(source,job)
        with Store.open(job) as s:
            doc=s.meta('document')
            for r in s.rows():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            doc['pages'][0]['links'].extend([{'kind':'page','page':1},{'kind':'page','page':1},{'kind':'page','page':2}])
            headings=[n for n in doc['nodes'] if n['kind'] in ('text','heading') and n.get('ids')][:2]
            for h in headings:
                h['kind']='heading';h['heading_level']=1;h['toc_include']=False
            with s.db:s.set_meta('document',doc)
        out=root/'compact_links.pdf';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['links_and_navigation_verified'])
        with pymupdf.open(out) as pdf:
            rendered=''.join(p.get_text() for p in pdf)
            self.assertNotIn('Перейти по ссылке',rendered)
            self.assertIn('Переходы (стр. оригинала):',rendered)

if __name__=='__main__':unittest.main()
