import io
import zipfile
from pathlib import Path
import pymupdf as fitz
from PIL import Image


def make_epub(path, unsafe=False):
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('mimetype','application/epub+zip',compress_type=zipfile.ZIP_STORED)
        z.writestr('META-INF/container.xml','<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
        z.writestr('OEBPS/book.opf','<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Product Book</dc:title><dc:language>en</dc:language></metadata><manifest><item id="c" href="chapter.xhtml" media-type="application/xhtml+xml"/><item id="i" href="image.png" media-type="image/png"/></manifest><spine><itemref idref="c"/></spine></package>')
        z.writestr('OEBPS/chapter.xhtml','<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Product Book</title></head><body><h1 id="chapter">Discovery</h1><p>Prioritize <em>outcomes</em>, not output. Revenue 25% <a href="#note">[1]</a>.</p><table><tr><th>Metric</th><th>Value</th></tr><tr><td>Revenue</td><td>25%</td></tr></table><img src="image.png" alt="Growth diagram"/><aside id="note">A footnote.</aside></body></html>')
        pic=io.BytesIO();Image.new('RGB',(20,20),'blue').save(pic,format='PNG')
        z.writestr('OEBPS/image.png',pic.getvalue())
        if unsafe: z.writestr('../escape.txt','bad')


def make_pdf(path, scan=False):
    doc=fitz.open();p=doc.new_page(width=500,height=650)
    if scan:
        pic=io.BytesIO();Image.new('RGB',(400,500),'white').save(pic,format='PNG')
        p.insert_image(fitz.Rect(20,20,480,630),stream=pic.getvalue())
    else:
        p.insert_text((40,45),'Product discovery',fontsize=20)
        p.insert_text((40,80),'Revenue grows by 25% in 2025.',fontsize=11)
        for y in (120,150,180): p.draw_line((40,y),(340,y))
        for x in (40,190,340): p.draw_line((x,120),(x,180))
        p.insert_text((48,140),'Metric');p.insert_text((198,140),'Value')
        p.insert_text((48,170),'Revenue');p.insert_text((198,170),'25%')
        p.draw_rect(fitz.Rect(40,220,120,280),color=(0,0,1),fill=(0.8,0.9,1))
        p.insert_text((42,300),'Figure 1: Growth')
        p.insert_text((40,360),'[1] Evidence and assumptions',fontsize=8)
        p.insert_link({'kind':fitz.LINK_URI,'from':fitz.Rect(40,350,200,365),'uri':'https://example.com/evidence'})
        doc.set_toc([[1,'Product discovery',1]])
    doc.save(path);doc.close()
