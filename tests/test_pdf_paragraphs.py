import unittest
from booktranslate.pdf_paragraphs import reconstruct,normalize,restore_raw


def fragment(text,x=100,y=100,kind='text',block=1,font='Body',size=10):
    return {'kind':kind,'text':text,'bbox':[x,y,470,y+12],
            'lines':[{'text':text,'bbox':[x,y,470,y+12],'font':font,'size':size,'block':block}]}


class ParagraphTests(unittest.TestCase):
    def test_extraction_records_raw_text_and_split_paragraph_identity(self):
        import tempfile
        from pathlib import Path
        import pymupdf
        from booktranslate.documents import extract_pdf
        from booktranslate.model import Config
        from booktranslate.store import Store
        from booktranslate.units import make_units
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            root=Path(tmp);source=root/'source.pdf';job=root/'job';job.mkdir()
            with pymupdf.open() as pdf:
                page=pdf.new_page()
                page.insert_text((100,100),'A long paragraph explains a context-',fontsize=10)
                page.insert_text((100,113),'dependent choice and continues with more content. '*3,fontsize=10)
                pdf.save(source)
            doc,blocks=extract_pdf(source,job,Config(max_chars=100))
            body=[b for b in blocks if b.kind=='text']
            self.assertGreater(len(body),1)
            self.assertEqual(len({b.meta['paragraph_id'] for b in body}),1)
            raw=body[0].meta['raw_source']
            full=' '.join(b.text for b in body)
            self.assertIn('context-dependent',full)
            self.assertIn('\n',raw)
            self.assertEqual(restore_raw(body[0].meta['normalized_source'],raw,body[0].meta['normalization_edits']),raw)
            self.assertNotIn('extraction_text_mismatch',doc['pages'][0]['flags'])
            with Store.create(job,source,Config(max_chars=100),doc,blocks) as s:
                units=make_units(s,max_chars=1200)
                self.assertEqual(len(units),1)
                self.assertEqual(len(units[0]['parts']),len(body))

    def test_list_continuations_rejoin_but_new_entries_do_not(self):
        source=[fragment('¡ You can include regu\xad',x=118),fragment('latory ease as a criterion.',x=130,y=113,block=2),
                fragment('¡ Ready data may quickly',x=118,y=128,block=3),fragment('become a showstopper.',x=130,y=141,block=4)]
        result=reconstruct(source)
        self.assertEqual(len(result),2)
        self.assertEqual(normalize(result[0]['text'])[0],'¡ You can include regulatory ease as a criterion.')
        self.assertEqual(sum(len(p['lines']) for p in result),4)

    def test_boundaries_columns_gaps_headings_and_images(self):
        cases=[fragment('lowercase continuation',x=310,y=113),fragment('lowercase continuation',y=145),
               fragment('New Heading',y=113,kind='heading'),{'kind':'image','bbox':[100,112,450,150]},
               fragment('lowercase continuation',y=113,font='Mono')]
        for other in cases:
            with self.subTest(other=other):self.assertEqual(len(reconstruct([fragment('An unfinished source sentence'),other])),2)

    def test_no_guessing_hard_hyphens_and_audit_roundtrip(self):
        raw=' A regu\xad\nlatory rule and a context-\ndependent choice. '
        text,edits=normalize(raw)
        self.assertEqual(text,'A regulatory rule and a context-dependent choice.')
        self.assertEqual(restore_raw(text,raw,edits),raw)
        with self.assertRaises(ValueError):restore_raw(text+' invented',raw,edits)
        with self.assertRaises(ValueError):restore_raw('a','ab',[{'start':1,'end':2,'replacement':''}])

    def test_indented_new_paragraph_is_separate_inside_one_pdf_block(self):
        from booktranslate.pdf_structure import BookStyle
        style=object.__new__(BookStyle);style.body=10
        def line(t,x,y):return {'bbox':[x,y,450,y+12],'spans':[{'text':t,'size':10,'font':'Body','bbox':[x,y,450,y+12]}]}
        result=style.groups({'lines':[line('Previous paragraph ends.',100,100),line('A new indented paragraph.',112,113)]})
        self.assertEqual(len(result),2)

    def test_literal_urls_and_code_keep_their_layout_and_spelling(self):
        raw='See https://example.com\n/path-name?q=AI#part'
        self.assertEqual(normalize(raw)[0],raw)
        self.assertEqual(normalize('x = first\n  + second',literal=True)[0],'x = first\n  + second')

    def test_unicode_layout_spaces_remain_auditable(self):
        raw='\u2003Heading\nText\u00a0';text,edits=normalize(raw)
        self.assertEqual(restore_raw(text,raw,edits),raw)

    def test_new_bullet_inside_native_block_is_not_the_previous_paragraph(self):
        from booktranslate.pdf_structure import BookStyle
        style=object.__new__(BookStyle);style.body=10
        def line(t,y,x):return {'bbox':[x,y,450,y+12],'spans':[{'text':t,'size':10,'font':'Body','bbox':[x,y,450,y+12]}]}
        groups=style.groups({'lines':[line('¡ First item continues',100,100),line('on the next line.',113,112),line('¡ Second item',128,100)]})
        self.assertEqual(len(groups),2)
        self.assertEqual(len(groups[0]['source_lines']),2)

    def test_alphabetic_and_roman_list_entries_keep_continuations_separate(self):
        from booktranslate.pdf_structure import BookStyle
        style=object.__new__(BookStyle);style.body=10
        for a,b in [('a)','b)'),('i.','ii.')]:
            def line(t,x,y):return {'bbox':[x,y,450,y+12],'spans':[{'text':t,'size':10,'font':'Body','bbox':[x,y,450,y+12]}]}
            groups=style.groups({'lines':[line(a+' First item',100,100),line('continued here.',112,113),line(b+' Second item',100,126)]})
            self.assertEqual(len(groups),2);self.assertEqual(len(groups[0]['source_lines']),2)

    def test_literal_indentation_survives_storage_and_part_boundaries(self):
        from booktranslate.model import add_text,Config
        raw='    first_operation()\n    second_operation()\n'*10;blocks=[]
        add_text(blocks,raw,'text','p1',Config(max_chars=100),preserve_whitespace=True)
        self.assertEqual(''.join(b.text for b in blocks),raw)

    def test_numbered_tab_list_with_soft_hyphen_and_lead_font_rejoins(self):
        left=fragment('4\t Data cleaning—logged consistently by Mix\xad',x=114,y=416,font='Demi',size=10)
        right=fragment('panel, sparing Stefano messy datasets.',x=126,y=430,block=2,font='Roman',size=10)
        result=reconstruct([left,right])
        self.assertEqual(len(result),1)
        self.assertIn('Mixpanel',normalize(result[0]['text'])[0])


if __name__=='__main__':unittest.main()
