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

    def test_bullet_circles_and_adjacent_prose_next_to_icon_are_not_captured_as_giant_figures(self):
        import io
        from PIL import Image
        path=self.root/'bullets_and_avatar.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=612,height=792)
            # 1. Four tiny 4.5pt vector bullet circles below 'rules:'
            p.insert_text((137,560),'rules:',fontsize=12)
            for y in (577,595,613,631):
                p.draw_circle((155,y),2.25,color=(0,0,0))
            p.insert_text((197,580),'The computer goes first.',fontsize=12)
            # 2. Small 78x78pt raster avatar next to a prose line
            pic=io.BytesIO();Image.new('RGB',(105,105),'gray').save(pic,format='PNG')
            p.insert_image(pymupdf.Rect(167,140,246,218),stream=pic.getvalue())
            p.insert_text((246,214),'There once was a tech called AI,',fontsize=12)
            # 3. HTML conversion artifact line
            p.insert_text((72,100),'F="htt_1466',fontsize=12)
            # 4. Double-layered 0.75pt blue hyperlink underline (must not become a figure)
            for col in ((0,0,1),(0.3,0.48,0.66)):
                p.draw_rect(pymupdf.Rect(137,700,317,700.75),color=None,fill=col)
            p.insert_text((137,698),'https://example.com/note',fontsize=10)
            pdf.save(path)
        job=self.root/'ba_job';prepare(path,job,Config())
        with Store.open(job) as s:
            doc=s.meta('document');rows={r['id']:r for r in s.rows()}
            all_src=' '.join(r['source'] for r in rows.values())
            self.assertIn('rules:',all_src)
            self.assertIn('There once was a tech called AI,',all_src)
            self.assertNotIn('htt_1466',all_src)
            self.assertFalse(any('extraction_text_mismatch' in p['flags'] for p in doc['pages']))
            figs=[n for n in doc['nodes'] if n['kind']=='image' and n.get('role')=='figure']
            self.assertEqual(len(figs),1)
            for r in rows.values():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            build_pdf(s,self.root/'ba_out.pdf',{r['id']:r for r in s.rows()},{'state':'complete'})
        with pymupdf.open(self.root/'ba_out.pdf') as out_pdf:
            for info in out_pdf[0].get_image_info() + (out_pdf[1].get_image_info() if len(out_pdf)>1 else []):
                box=pymupdf.Rect(info['bbox'])
                self.assertLess(box.width,120)
                self.assertLess(box.height,120)

    def test_preserve_visual_blocks_keeps_tables_diagrams_and_strict_captions_as_high_dpi_images(self):
        path=self.root/'visual_blocks.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=504,height=662)
            p.insert_text((72,66),'You can see how different OpenAI models tokenize text across lines',fontsize=10.5)
            p.insert_text((72,80),'on the OpenAI website.',fontsize=10.5)
            p.insert_text((72,94),'Figure 1-2 shows these two types of language models.',fontsize=10.5)
            p.draw_rect(pymupdf.Rect(110,105,220,220),color=(0,0,0),fill=(0.85,0.92,0.98))
            p.draw_rect(pymupdf.Rect(270,105,390,220),color=(0,0,0),fill=(0.85,0.92,0.98))
            p.draw_line((220,162),(270,162))
            p.insert_text((130,160),'Encoder',fontsize=10)
            p.insert_text((290,160),'Decoder',fontsize=10)
            p.insert_text((72,238),'Figure 1-2. Autoregressive language model and masked language model.',fontsize=10.5)
            p.insert_text((72,290),'Table 1-1. Training samples for language modeling.',fontsize=10)
            for y in (310,340,370):p.draw_line((72,y),(320,y))
            for x in (72,190,320):p.draw_line((x,310),(x,370))
            p.insert_text((80,330),'Input');p.insert_text((198,330),'Target')
            p.insert_text((80,360),'I love');p.insert_text((198,360),'street food')
            p.insert_text((72,410),'In Table 1-1, markers separate sequences in prose.',fontsize=10.5)
            pdf.save(path)
        job=self.root/'vb_job';prepare(path,job,Config(preserve_visual_blocks=True))
        with Store.open(job) as s:
            doc=s.meta('document');rows={r['id']:r for r in s.rows()}
            all_src=' '.join(r['source'] for r in rows.values())
            # Surrounding prose stays translatable (including short last line right above figure)
            self.assertIn('on the OpenAI website.',all_src)
            self.assertIn('Figure 1-2 shows these two types of language models.',all_src)
            self.assertIn('In Table 1-1, markers separate sequences in prose.',all_src)
            # Table cells and formal Figure/Table captions are preserved in original image crops
            self.assertNotIn('Encoder',all_src)
            self.assertNotIn('Decoder',all_src)
            self.assertNotIn('Autoregressive language model',all_src)
            self.assertNotIn('Training samples for language modeling',all_src)
            self.assertNotIn('street food',all_src)
            self.assertFalse(any('extraction_text_mismatch' in pg['flags'] for pg in doc['pages']))
            self.assertEqual([n for n in doc['nodes'] if n['kind']=='table'],[])
            figs=[n for n in doc['nodes'] if n['kind']=='image' and n.get('role')=='figure']
            self.assertEqual(len(figs),2)
            self.assertTrue(all(f.get('dpi')==240 for f in figs))
            for r in rows.values():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            out=self.root/'vb_out.pdf';build_pdf(s,out,{r['id']:r for r in s.rows()},{'state':'complete'})
            from booktranslate.integrity import verify_output
            self.assertEqual(verify_output(job,out)['verified_images'],2)

    def test_side_icon_pairs_with_text_and_mixed_mono_stays_indented_prose(self):
        import io
        from PIL import Image
        from booktranslate.integrity import verify_output
        path=self.root/'side_and_mono.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=504,height=662)
            p.insert_text((72,70),'Regular body text at left margin.',fontsize=10.5)
            p.insert_text((72,95),'More regular body text at left margin.',fontsize=10.5)
            # Side-by-side icon whose y0 is slightly below its companion prose block
            pic=io.BytesIO();Image.new('RGB',(105,138),'navy').save(pic,format='PNG')
            p.insert_image(pymupdf.Rect(89,140,127,190),stream=pic.getvalue())
            p.insert_text((137,148),'In this book, language model means autoregressive.',fontsize=10.5)
            # Indented mixed italic+mono prose line vs pure mono block
            p.insert_text((90,230),'Prompt (from user): ',fontname='tiit',fontsize=9.3)
            p.insert_text((185,230),'"To be or not to be"',fontname='cour',fontsize=8.8)
            p.insert_text((90,260),'Pure code line only',fontname='cour',fontsize=8.8)
            pdf.save(path)
        job=self.root/'sm_job';prepare(path,job,Config(preserve_visual_blocks=True))
        with Store.open(job) as s:
            rows={r['id']:r for r in s.rows()}
            prompt_row=next(r for r in rows.values() if 'Prompt' in r['source'])
            pure_row=next(r for r in rows.values() if 'Pure code' in r['source'])
            self.assertFalse(prompt_row['meta'].get('mono'))
            self.assertTrue(pure_row['meta'].get('mono'))
            for r in rows.values():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            out=self.root/'sm_out.pdf';build_pdf(s,out,{r['id']:r for r in s.rows()},{'state':'complete'})
            self.assertEqual(verify_output(job,out)['verified_images'],1)
        with pymupdf.open(out) as out_pdf:
            img_box=pymupdf.Rect(out_pdf[0].get_image_info()[0]['bbox'])
            txt_boxes=out_pdf[0].search_for('autoregressive')
            self.assertTrue(txt_boxes)
            self.assertLess(img_box.x1,txt_boxes[0].x0)
            self.assertLess(abs(img_box.y0-txt_boxes[0].y0),20)

    def test_footnotes_and_uri_links_move_to_bottom_of_page_under_rule(self):
        from booktranslate.integrity import verify_output
        path=self.root/'footnotes.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=504,height=662)
            p.insert_text((72,80),'First regular paragraph on the page.',fontsize=10.5)
            p.insert_text((72,110),'Second regular paragraph below the first.',fontsize=10.5)
            p.insert_text((72,560),'2 Small footnote placed at the bottom of source page.',fontsize=8.0)
            p.insert_link({'kind':pymupdf.LINK_URI,'from':pymupdf.Rect(72,70,220,85),'uri':'https://example.com/fn'})
            pdf.save(path)
        job=self.root/'fn_job';prepare(path,job,Config(preserve_visual_blocks=True))
        with Store.open(job) as s:
            for r in s.rows():s.save_result(r['id'],'Перевод '+r['source'],[],{})
            out=self.root/'fn_out.pdf';build_pdf(s,out,{r['id']:r for r in s.rows()},{'state':'complete'})
            self.assertTrue(verify_output(job,out)['links_and_navigation_verified'])
        with pymupdf.open(out) as out_pdf:
            page=out_pdf[-1]
            second_y=page.search_for('Second regular')[0].y1
            fn_y=page.search_for('Small footnote')[0].y0
            url_y=page.search_for('https://example.com/fn')[0].y0
            # Both footnote text and external URL must sit below the body paragraphs under a horizontal rule.
            self.assertGreater(fn_y,second_y+40)
            self.assertGreater(url_y,second_y+40)
            self.assertTrue(any(d['rect'].y0>second_y and d['rect'].y1<min(fn_y,url_y)+2 and d['rect'].width>60 for d in page.get_drawings()))

    def test_footnote_sync_converges_when_footnote_shifts_with_latched_reserve(self):
        from reportlab.platypus import Paragraph
        from reportlab.lib.styles import ParagraphStyle
        from booktranslate.export import BookDoc, FootnoteSync

        doc=BookDoc(str(self.root/'dummy.pdf'))
        sync=FootnoteSync(doc)
        note=Paragraph('Note text',ParagraphStyle('fn',fontSize=8,leading=10))
        note._fn_key='n1'
        # Simulate downstream shifts through pass 5, leaving latched reserves on prior pages.
        for p in range(1,6):
            sync.beforeBuild()
            doc._next_notes={p:[note]}
            sync.afterBuild()
            self.assertFalse(sync.isSatisfied())
        self.assertIn(4,doc._reserved_h)
        sync.beforeBuild()
        doc._next_notes={5:[note]}
        sync.afterBuild()
        self.assertTrue(sync.isSatisfied())

    def test_extract_pdf_attaches_inline_uri_anchors_without_neighbor_or_unanchored_links(self):
        path=self.root/'inline_anchors.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=504,height=662)
            p.insert_text((72,80),'See model docs and check this model guide across the',fontsize=10.5)
            p.insert_text((72,95),'next line for details.',fontsize=10.5)
            second_model=p.search_for('model guide across the')[0]
            next_line=p.search_for('next line')[0]
            p.insert_link({'kind':pymupdf.LINK_URI,'from':second_model,'uri':'https://example.com/guide'})
            p.insert_link({'kind':pymupdf.LINK_URI,'from':next_line,'uri':'https://example.com/guide'})
            p.insert_link({'kind':pymupdf.LINK_URI,'from':pymupdf.Rect(72,400,150,420),'uri':'https://example.com/unanchored'})
            pdf.save(path)
        job=self.root/'inline_job';prepare(path,job,Config(preserve_visual_blocks=True))
        with Store.open(job) as s:
            rows=s.rows()
            doc=s.meta('document')
        self.assertEqual(len(rows),1)
        inline=rows[0]['meta'].get('inline_links',[])
        self.assertEqual(len(inline),1)
        txt=rows[0]['source']
        self.assertEqual(txt[inline[0]['start']:inline[0]['end']],'model guide across the next line')
        self.assertEqual(inline[0]['uri'],'https://example.com/guide')
        links={l['uri']:l for l in doc['pages'][0]['links'] if l['kind']=='uri'}
        self.assertTrue(links['https://example.com/guide'].get('inline'))
        self.assertFalse(links['https://example.com/unanchored'].get('inline'))

    def test_inline_pdf_links_render_blue_clickable_words_and_keep_footnotes_below_rule(self):
        import json
        from unittest.mock import patch
        from booktranslate.integrity import verify_output
        from booktranslate.units import UnitModel,make_units

        path=self.root/'inline_render.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=504,height=662)
            p.insert_text((72,80),'Books about language models explain tokenization clearly.',fontsize=10.5)
            p.insert_text((72,560),'2 Small footnote placed at the bottom of source page.',fontsize=8.0)
            p.insert_link({'kind':pymupdf.LINK_URI,'from':p.search_for('language models')[0],'uri':'https://example.com/lm'})
            pdf.save(path)
        job=self.root/'inline_render_job';prepare(path,job,Config(preserve_visual_blocks=True))
        with Store.open(job) as s:
            units=make_units(s)
            client=UnitModel(Config())
            def fake_request(_path,body):
                payload=json.loads(body['messages'][0]['content'].split('\n',1)[1])
                answers=[]
                for pt in payload['source_parts']:
                    if '[[l0]]' in pt['source']:
                        answers.append({'id':pt['id'],'text':'Книги про [[l0]]языковые модели[[/l0]] понятно объясняют токенизацию.'})
                    else:
                        answers.append({'id':pt['id'],'text':'2 Маленькая сноска внизу исходной страницы.'})
                return {'done':True,'done_reason':'stop','message':{'content':json.dumps({'parts':answers,'issues':[]},ensure_ascii=False)}}
            with patch.object(client.ollama,'request',side_effect=fake_request):
                for u in units:
                    texts,_=client.translate(u,{'title':'Test'},[])
                    for bid,txt in texts.items():s.save_result(bid,txt,[],{})
            out=self.root/'inline_render_out.pdf'
            build_pdf(s,out,{r['id']:r for r in s.rows()},{'state':'complete'})
            self.assertTrue(verify_output(job,out)['links_and_navigation_verified'])
        with pymupdf.open(out) as out_pdf:
            page=out_pdf[-1]
            full_text=page.get_text()
            self.assertNotIn('https://example.com/lm',full_text)
            self.assertIn('языковые модели',full_text)
            self.assertIn('Маленькая сноска',full_text)
            uri_links=[l for l in page.get_links() if l.get('uri')=='https://example.com/lm']
            self.assertEqual(len(uri_links),1)
            link_rect=pymupdf.Rect(uri_links[0]['from'])
            anchor_rect=page.search_for('языковые модели')[0]
            self.assertTrue(link_rect.intersects(anchor_rect))
            # Anchored translated words must be blue (#245b8b) without changing surrounding body color.
            blue_spans=[s for b in page.get_text('dict')['blocks'] if b['type']==0 for l in b['lines'] for s in l['spans'] if s.get('color')==0x245b8b]
            self.assertTrue(any('языковые модели' in s['text'] for s in blue_spans))
