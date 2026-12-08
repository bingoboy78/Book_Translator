import tempfile
import unittest
import zipfile
from pathlib import Path
from lxml import etree
import pymupdf as fitz
from fixtures import make_pdf,make_epub
try:
    from booktranslate.export import export_job, write_report
    from booktranslate.pipeline import prepare
    from booktranslate.model import Config
    from booktranslate.store import Store
    READY=True
except ImportError: READY=False


class ExportTests(unittest.TestCase):
    def test_font_obfuscation_preserved_but_encrypted_text_rejected(self):
        source=self.root/'font.epub';make_epub(source)
        with zipfile.ZipFile(source) as z: entries={i.filename:z.read(i) for i in z.infolist()}
        entries['OEBPS/book.opf']=entries['OEBPS/book.opf'].replace(b'</manifest>',b'<item id="font" href="font.ttf" media-type="application/x-font-truetype"/></manifest>')
        entries['OEBPS/font.ttf']=b'obfuscated-font-bytes'
        encryption=b'<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#"><EncryptionMethod Algorithm="http://ns.adobe.com/pdf/enc#RC"/><CipherData><CipherReference URI="OEBPS/font.ttf"/></CipherData></EncryptedData></encryption>'
        entries['META-INF/encryption.xml']=encryption
        with zipfile.ZipFile(source,'w') as z:
            for name,data in entries.items(): z.writestr(name,data)
        job=self.root/'font-job';prepare(source,job,Config())
        with Store.open(job) as s:
            for r in s.rows():s.save_result(r['id'],'Перевод '+r['source'],[],{})
        out=self.root/'font-out.epub';export_job(job,out,allow_review=True)
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.read('OEBPS/font.ttf'),entries['OEBPS/font.ttf'])
            self.assertEqual(z.read('META-INF/encryption.xml'),encryption)
        entries['META-INF/encryption.xml']=encryption.replace(b'OEBPS/font.ttf',b'OEBPS/chapter.xhtml')
        with zipfile.ZipFile(source,'w') as z:
            for name,data in entries.items(): z.writestr(name,data)
        with self.assertRaises(ValueError):prepare(source,self.root/'rejected',Config())

    def setUp(self):
        self.assertTrue(READY,'Exporter not implemented')
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def ready(self,ext):
        f=self.root/('source.'+ext);(make_epub if ext=='epub' else make_pdf)(f)
        job=self.root/'job';prepare(f,job,Config())
        with Store.open(job) as s:
            for r in s.rows(): s.save_result(r['id'],'Перевод '+r['source'],[],{})
        return f,job

    def test_epub_keeps_images_ids_inline_links_and_russian_language(self):
        source,job=self.ready('epub');out=self.root/'out.epub'
        export_job(job,out,allow_review=True)
        with zipfile.ZipFile(source) as a,zipfile.ZipFile(out) as b:
            self.assertEqual(a.namelist(),b.namelist())
            self.assertEqual(b.infolist()[0].filename,'mimetype')
            self.assertEqual(b.infolist()[0].compress_type,zipfile.ZIP_STORED)
            self.assertEqual(a.read('OEBPS/image.png'),b.read('OEBPS/image.png'))
            root=etree.fromstring(b.read('OEBPS/chapter.xhtml'))
            self.assertEqual(root.get('lang'),'ru')
            self.assertEqual(root.xpath('string(//*[local-name()="a"]/@href)'),'#note')
            self.assertEqual(root.xpath('string(//*[local-name()="em"])'),'Перевод outcomes')
            self.assertTrue(root.xpath('//*[@id="note"]'))

    def test_pdf_has_cyrillic_chapters_and_links_without_page_snapshots(self):
        source,job=self.ready('pdf');out=self.root/'out.pdf'
        export_job(job,out,allow_review=True)
        with fitz.open(out) as d:
            self.assertIn('Перевод',''.join(p.get_text() for p in d))
            self.assertTrue(any(p.get_images() for p in d))
            self.assertTrue(all(info['width']<400 and info['height']<400 for p in d for info in p.get_image_info()))
            self.assertNotIn('Страница источника',''.join(p.get_text() for p in d))
            self.assertTrue(d.get_toc())
            self.assertTrue(any(l.get('uri')=='https://example.com/evidence' for p in d for l in p.get_links()))

    def test_pdf_paragraph_across_pages_ignores_generated_footer_but_detects_missing_body(self):
        from booktranslate.integrity import verify_output
        source,job=self.ready('pdf')
        with Store.open(job) as s:
            first=s.rows()[0]['id']
            s.save_result(first,'Длинный абзац с сохранением всех слов и связей. '*250,[],{})
        out=self.root/'split.pdf';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['source_assets_verified'])
        # Deleting one body word must still be caught after footer exclusion.
        damaged=self.root/'missing.pdf'
        with fitz.open(out) as doc:
            # Chapter TOC now also mentions the opening words; remove body text.
            body_start=doc.get_toc()[0][2]-1
            for page in list(doc)[body_start:]:
                boxes=page.search_for('Длинный')
                if boxes:
                    page.add_redact_annot(boxes[0]);page.apply_redactions();break
            doc.save(damaged)
        with self.assertRaisesRegex(ValueError,'PDF text missing'):verify_output(job,damaged)

    def test_xhtml_doctype_preserves_exact_tree_and_existing_meta(self):
        from booktranslate.integrity import verify_output
        from booktranslate.epub import parse_xml
        for existing_meta in (False,True):
            with self.subTest(existing_meta=existing_meta):
                source=self.root/f'doctype-{existing_meta}.epub';make_epub(source)
                with zipfile.ZipFile(source) as z:entries={n:z.read(n) for n in z.namelist()}
                chapter=entries['OEBPS/chapter.xhtml']
                if existing_meta:
                    chapter=chapter.replace(b'<head>',b'<head><meta name="author" content="Original author"/>')
                doctype=b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">'
                entries['OEBPS/chapter.xhtml']=doctype+chapter
                with zipfile.ZipFile(source,'w') as z:
                    for name,data in entries.items():z.writestr(name,data)
                job=self.root/f'doctype-job-{existing_meta}';prepare(source,job,Config())
                with Store.open(job) as s:
                    for r in s.rows():s.save_result(r['id'],'Перевод '+r['source'],[],{})
                out=self.root/f'doctype-out-{existing_meta}.epub';export_job(job,out,allow_review=True)
                with zipfile.ZipFile(out) as z:
                    original=parse_xml(entries['OEBPS/chapter.xhtml']);rebuilt=parse_xml(z.read('OEBPS/chapter.xhtml'))
                    self.assertEqual([e.tag for e in original.iter()],[e.tag for e in rebuilt.iter()])
                    self.assertEqual(rebuilt.getroottree().docinfo.doctype,original.getroottree().docinfo.doctype)
                    self.assertEqual(rebuilt.xpath('//*[local-name()="meta"]/@content'),['Original author'] if existing_meta else [])
                self.assertTrue(verify_output(job,out)['markup_links_preserved'])

    def test_export_refuses_source_existing_result_and_unfinished_job(self):
        source,job=self.ready('pdf')
        with self.assertRaises(ValueError):export_job(job,source,allow_review=True)
        out=self.root/'out.pdf';out.write_bytes(b'keep')
        with self.assertRaises(FileExistsError):export_job(job,out,allow_review=True)
        self.assertEqual(out.read_bytes(),b'keep')
        with Store.open(job) as s:
            with s.db:s.db.execute("UPDATE blocks SET status='pending',translation=NULL WHERE seq=0")
        with self.assertRaises(ValueError):export_job(job,self.root/'new.pdf',allow_review=True)

    def test_review_report_escapes_source_and_shows_missing_block(self):
        source,job=self.ready('pdf')
        with Store.open(job) as s:
            with s.db:s.db.execute("UPDATE blocks SET source='<script>alert(1)</script>',status='error',translation='' WHERE seq=0")
        path=write_report(job)
        html=path.read_text(encoding='utf8')
        self.assertNotIn('<script>alert(1)</script>',html)
        self.assertIn('&lt;script&gt;',html)
        self.assertIn('error',html)

    def test_changed_snapshot_is_rejected_without_output(self):
        source,job=self.ready('epub')
        with (job/'source.epub').open('ab') as f: f.write(b'changed')
        out=self.root/'changed.epub'
        with self.assertRaisesRegex(ValueError,'Snapshot'): export_job(job,out,allow_review=True)
        self.assertFalse(out.exists())

    def test_comment_and_processing_instruction_tails_are_translated(self):
        source=self.root/'source.epub';make_epub(source)
        with zipfile.ZipFile(source) as z: entries={i.filename:z.read(i) for i in z.infolist()}
        entries['OEBPS/chapter.xhtml']=b'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>First.<!-- layout -->Second critical sentence.<?layout test?>Third sentence.</p></body></html>'
        with zipfile.ZipFile(source,'w') as z:
            for name,data in entries.items():z.writestr(name,data)
        job=self.root/'job';prepare(source,job,Config())
        with Store.open(job) as s:
            self.assertIn('Second critical sentence.',[r['source'] for r in s.rows()])
            self.assertIn('Third sentence.',[r['source'] for r in s.rows()])
            for r in s.rows():s.save_result(r['id'],'Переведено',[],{})
        out=self.root/'out.epub';export_job(job,out,allow_review=True)
        with zipfile.ZipFile(out) as z:
            root=etree.fromstring(z.read('OEBPS/chapter.xhtml'))
            self.assertNotIn('critical',''.join(root.itertext()))
            self.assertEqual(len(root.xpath('//comment()')),1)

    def test_epub_with_overwritten_duplicate_opf_uses_latest_and_deduplicates_output(self):
        import warnings
        from booktranslate.integrity import verify_output
        source=self.root/'dup_opf.epub';make_epub(source)
        with zipfile.ZipFile(source) as z:
            entries=[(i.filename,z.read(i)) for i in z.infolist()]
        opf_name,opf_data=next((n,d) for n,d in entries if n.endswith('.opf'))
        stale_opf=opf_data.replace(b'Sample Book',b'Stale Duplicate Title') if b'Sample Book' in opf_data else opf_data
        with warnings.catch_warnings():
            warnings.simplefilter('ignore',UserWarning)
            with zipfile.ZipFile(source,'w') as z:
                for name,data in entries:
                    if name==opf_name:z.writestr(name,stale_opf)
                    z.writestr(name,data)
        with zipfile.ZipFile(source) as z:
            self.assertEqual(z.namelist().count(opf_name),2)
        job=self.root/'dup_job';prepare(source,job,Config())
        with Store.open(job) as s:
            for r in s.rows():s.save_result(r['id'],'Переведено',[],{})
        out=self.root/'dup_out.epub';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['markup_links_preserved'])
        with zipfile.ZipFile(out) as z:
            self.assertEqual(len(z.namelist()),len(set(z.namelist())))
            self.assertEqual(z.namelist().count(opf_name),1)

    def test_epub_skips_missing_non_spine_manifest_resource_but_rejects_missing_spine(self):
        from booktranslate.integrity import verify_output
        source=self.root/'dangling.epub';make_epub(source)
        with zipfile.ZipFile(source) as z:
            entries={i.filename:z.read(i) for i in z.infolist()}
        opf_name=next(n for n in entries if n.endswith('.opf'))
        entries[opf_name]=entries[opf_name].replace(
            b'</manifest>',b'  <item id="dangling_toc" href="toc01.html" media-type="application/xhtml+xml"/>\n</manifest>'
        )
        with zipfile.ZipFile(source,'w') as z:
            for name,data in entries.items():z.writestr(name,data)
        job=self.root/'dangling_job';prepare(source,job,Config())
        with Store.open(job) as s:
            doc=s.meta('document')
            self.assertTrue(any(f.get('code')=='missing_manifest_resource' and f.get('location','').endswith('toc01.html') for f in doc.get('flags',())))
            for r in s.rows():s.save_result(r['id'],'Переведено',[],{})
        out=self.root/'dangling_out.epub';export_job(job,out,allow_review=True)
        self.assertTrue(verify_output(job,out)['markup_links_preserved'])
        # Missing file referenced by <spine> must still fail loudly.
        broken=self.root/'broken_spine.epub'
        with zipfile.ZipFile(source) as zin,zipfile.ZipFile(broken,'w') as zout:
            for info in zin.infolist():
                if not info.filename.endswith('.xhtml') and not info.filename.endswith('.html'):
                    zout.writestr(info,zin.read(info))
        with self.assertRaisesRegex(ValueError,'Missing EPUB resource'):
            prepare(broken,self.root/'broken_job',Config())


if __name__=='__main__':unittest.main()
