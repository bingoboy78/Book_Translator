from collections import Counter
from contextlib import nullcontext
from html import escape
import json
import os
from pathlib import Path
import tempfile
import zipfile
from io import BytesIO
from urllib.parse import urlsplit
from lxml import etree
import pymupdf as fitz
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, LongTable, TableStyle, PageBreak, Flowable
from reportlab.platypus.tableofcontents import TableOfContents
from .epub import parse_xml, local
from .model import atomic_json
from .store import Store, JobLock
from .pipeline import status
from .pdf_structure import presentation,LAYOUT_KEYWORD,navigation_title,image_pixmap

FONT_DIR=Path(__file__).resolve().parent.parent/'fonts'


def combined(ids, rows):
    parts=[]
    for bid in ids:
        if bid not in rows or not rows[bid]['translation'] or rows[bid]['status'] in ('pending','error'):
            raise ValueError('Untranslated or missing block: '+bid)
        parts.append(rows[bid]['translation'])
    return ' '.join(parts)


def validate_coverage(document,rows):
    used=[]
    for node in document['nodes']:
        used.extend(node.get('ids',[]))
        for row in node.get('cells',[]):
            for ids in row: used.extend(ids)
    for outline in document.get('outlines',[]):used.extend(outline.get('ids',[]))
    if set(used)!=set(rows) or any(n!=1 for n in Counter(used).values()):
        raise ValueError('Document/block coverage mismatch; refusing export')


def write_report(job):
    summary=status(job)
    with Store.open(job) as s:
        rows=s.rows();document=s.meta('document')
        data={'summary':summary,'blocks':rows,'source_hash':s.meta('source_hash'),
              'model_digest':s.meta('model_digest'),'config':s.meta('config')}
        atomic_json(s.job/'report.json',data)
        esc=lambda x:escape(str(x),quote=True)
        warnings=''.join(f"<li>{esc(w['location'])}: {esc(w['code'])}</li>" for w in summary['document_warnings'])
        cards=[]
        for r in rows:
            cards.append(f'''<article class="{esc(r['status'])}" id="{esc(r['id'])}">
            <header><b>{esc(r['id'])}</b> · {esc(r['location'])} · {esc(r['status'])}</header>
            <p class="flags">{esc(', '.join(r['flags']))}</p><div class="pair"><section><small>Оригинал</small><pre>{esc(r['source'])}</pre></section>
            <section><small>Перевод</small><pre>{esc(r['translation'] or 'Ещё не переведено')}</pre></section></div></article>''')
        previews=''.join(f'<details><summary>Оригинал страницы {p["page"]} · {esc(", ".join(p["flags"]))}</summary><img loading="lazy" src="{esc(p["preview"])}" alt="Страница {p["page"]}"></details>' for p in document.get('pages',[]))
        html=f'''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' data: file:; style-src 'unsafe-inline'">
        <title>Проверка перевода — {esc(document['title'])}</title><style>
        *{{box-sizing:border-box}}body{{font:16px/1.55 Segoe UI,Arial,sans-serif;background:#f4f6f8;color:#182b3a;margin:0 auto;padding:24px;max-width:1200px}}
        h1{{font-size:28px;overflow-wrap:anywhere}}.lead,article,details{{background:white;border:1px solid #dce3e8;border-radius:10px;padding:18px;margin:16px 0}}
        .pair{{display:grid;grid-template-columns:1fr 1fr;gap:24px}}pre{{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0}}small{{color:#526575}}
        .needs_review,.error{{border-left:5px solid #bc5620}}.approved{{border-left:5px solid #24835a}}.flags{{color:#964311;overflow-wrap:anywhere}}header{{overflow-wrap:anywhere}}img{{max-width:100%;height:auto}}summary{{cursor:pointer}}li{{overflow-wrap:anywhere}}
        @media(max-width:700px){{body{{padding:12px}}.pair{{grid-template-columns:1fr;gap:12px}}}}
        </style><h1>{esc(document['title'])}</h1><div class="lead"><b>Статус: {esc(summary['state'])}</b>
        <p>Блоков: {summary['total']} · осталось: {summary['pending']} · требуют просмотра: {summary['needs_review']}.</p>
        <p>Автоматические проверки не доказывают смысловую точность. Сверьте термины, отрицания, таблицы, сноски и надписи на схемах. Изображения оригинала сохранены; надписи внутри них автоматически не заменяются.</p>
        <p>Исправления принимаются командой review из UTF-8 файла. Используйте идентификатор блока из карточки и укажите причину исправления.</p>
        <p><a href="{esc(s.meta('snapshot') or '')}">Сохранённый оригинал</a> · <a href="report.json">Подробный журнал JSON</a></p></div>
        <details open><summary>Проверка структуры документа ({len(summary['document_warnings'])})</summary><ul>{warnings or '<li>Замечаний автоматического извлечения нет.</li>'}</ul></details>
        {previews}{''.join(cards)}</html>'''
        dest=s.job/'review.html';tmp=s.job/'review.html.tmp';tmp.write_text(html,encoding='utf8');tmp.replace(dest)
        return dest


def build_epub(s,dest,rows):
    document=s.meta('document');groups={}
    for node in document['nodes']:groups.setdefault(node['member'],[]).append(node)
    with zipfile.ZipFile(s.job/'source.epub') as source,zipfile.ZipFile(dest,'w') as out:
        names=source.namelist()
        ordered=['mimetype']+[n for n in names if n!='mimetype']
        for name in ordered:
            data=source.read(name)
            if name in groups or name==document['opf']:
                root=parse_xml(data);elements=list(root.iter())
                for node in groups.get(name,[]):
                    el=elements[node['index']]
                    value=node['prefix']+combined(node['ids'],rows)+node['suffix']
                    if node['field'].startswith('@'):el.set(node['field'][1:],value)
                    else:setattr(el,node['field'],value)
                if local(root)=='html':
                    root.set('lang','ru');root.set('{http://www.w3.org/XML/1998/namespace}lang','ru')
                if name==document['opf']:
                    for el in root.xpath('//*[local-name()="language"]'):el.text='ru'
                doctype=root.getroottree().docinfo.doctype or None
                # libxml2's XHTML DTD serializer injects a Content-Type <meta>.
                # Detach its DTD hint, retaining the original declaration explicitly,
                # so serialization preserves the exact element/slot structure.
                root.getroottree().docinfo.clear()
                data=etree.tostring(root,encoding='UTF-8',xml_declaration=True,method='xml',doctype=doctype)
            info=source.getinfo(name)
            out.writestr(info,data,compress_type=zipfile.ZIP_STORED if name=='mimetype' else info.compress_type)
    with zipfile.ZipFile(dest) as out:
        if out.testzip():raise ValueError('EPUB integrity check failed')
        if set(out.namelist())!=set(names):raise ValueError('EPUB resources lost')
        for member in document['members']:parse_xml(out.read(member))


class BookDoc(SimpleDocTemplate):
    def afterFlowable(self,flowable):
        for page in getattr(flowable,'source_pages',()):self.canv.bookmarkPage(f'source-page-{page}')
        key=getattr(flowable,'bookmark',None)
        if key:
            self.canv.bookmarkPage(key)
            title=getattr(flowable,'toc_title',None)
            if title is not None:
                level=min(getattr(flowable,'toc_level',0),getattr(self,'_last_outline_level',-1)+1)
                self._last_outline_level=level
                self.canv.addOutlineEntry(title,key,level=level,closed=False)
                self.notify('TOCEntry',(level,title,self.page,key))

    def beforeDocument(self):self._last_outline_level=-1


class SourceAnchor(Flowable):
    def __init__(self,page):
        super().__init__();self.bookmark=f'source-page-{page}';self.width=0;self.height=0
    def draw(self):pass


class AnchoredParagraph(Paragraph):
    def split(self,*args):
        parts=super().split(*args)
        if parts:
            for attr in ('bookmark','toc_title','toc_level','source_pages'):
                if hasattr(self,attr):setattr(parts[0],attr,getattr(self,attr))
        return parts


class AnchoredTable(LongTable):
    def split(self,*args):
        parts=super().split(*args)
        if parts and hasattr(self,'source_pages'):parts[0].source_pages=self.source_pages
        return parts


def safe_url(url):
    return urlsplit(url).scheme.lower() in ('https','http','mailto')


def _register_fonts():
    for name,file in [('Book','DejaVuSans.ttf'),('BookBold','DejaVuSans-Bold.ttf'),
                      ('BookItalic','DejaVuSans-Oblique.ttf'),('BookBoldItalic','DejaVuSans-BoldOblique.ttf')]:
        font=FONT_DIR/file
        if not font.is_file():raise FileNotFoundError('Required font missing: '+str(font))
        pdfmetrics.registerFont(TTFont(name,str(font)))
    pdfmetrics.registerFontFamily('Book',normal='Book',bold='BookBold',italic='BookItalic',boldItalic='BookBoldItalic')
    mono_candidates=[FONT_DIR/'DejaVuSansMono.ttf',Path('C:/Windows/Fonts/consola.ttf')]
    mono_font='Book'
    for candidate in mono_candidates:
        if candidate.is_file():
            pdfmetrics.registerFont(TTFont('BookMono',str(candidate)))
            mono_font='BookMono'
            break
    return mono_font


def _table_layout(node,width,rows,cellstyle,headerstyle):
    col_ratios=node.get('col_ratios')
    cell_spans=node.get('cell_spans')
    raw_rows=node['cells']
    if not raw_rows:return [],[],[]
    ncols=len(col_ratios) if col_ratios else max(len(r) for r in raw_rows)
    if not col_ratios or len(col_ratios)!=ncols or sum(col_ratios)<=0:
        ratios=[1.0/ncols]*ncols
    else:
        total=sum(max(0.05,float(r)) for r in col_ratios)
        ratios=[max(0.05,float(r))/total for r in col_ratios]
    col_widths=[width*r for r in ratios]
    grid_rows=[];style_cmds=[]
    narrow=(ncols>=5)
    c_style=ParagraphStyle('NarrowCell',parent=cellstyle,fontSize=7.6,leading=10.5) if narrow else cellstyle
    h_style=ParagraphStyle('NarrowHeader',parent=headerstyle,fontSize=7.6,leading=10.5) if narrow else headerstyle
    for r_idx,row in enumerate(raw_rows):
        st=h_style if r_idx==0 else c_style
        if cell_spans and r_idx<len(cell_spans) and len(cell_spans[r_idx])==len(row):
            expanded=[];col_pos=0
            for c_idx,ids in enumerate(row):
                span=max(1,int(cell_spans[r_idx][c_idx]))
                if col_pos>=ncols:break
                span=min(span,ncols-col_pos)
                expanded.append(AnchoredParagraph(escape(combined(ids,rows)).replace('\n','<br/>'),st))
                for _ in range(span-1):expanded.append('')
                if span>1:style_cmds.append(('SPAN',(col_pos,r_idx),(col_pos+span-1,r_idx)))
                col_pos+=span
            while len(expanded)<ncols:expanded.append('')
            grid_rows.append(expanded[:ncols])
        else:
            padded=[AnchoredParagraph(escape(combined(ids,rows)).replace('\n','<br/>'),st) for ids in row[:ncols]]
            while len(padded)<ncols:padded.append('')
            grid_rows.append(padded)
    return grid_rows,col_widths,style_cmds


def build_pdf(s,dest,rows,summary,*,reader_copy=True,include_figures=True):
    mono_font=_register_fonts()
    body=ParagraphStyle('Body',fontName='Book',fontSize=10,leading=14.2,spaceAfter=7,splitLongWords=True)
    italic_body=ParagraphStyle('ItalicBody',parent=body,fontName='BookItalic')
    mono_body=ParagraphStyle('MonoBody',parent=body,fontName=mono_font,fontSize=8.8,leading=12.5,
                             backColor=colors.HexColor('#f4f6f8'),borderPadding=(6,8,6,8),leftIndent=8,rightIndent=8,spaceAfter=8)
    list_body=ParagraphStyle('ListBody',parent=body,leftIndent=16,firstLineIndent=-8,spaceAfter=5)
    callout_body=ParagraphStyle('CalloutBody',parent=body,backColor=colors.HexColor('#f2f6fa'),
                                borderPadding=(7,10,7,10),leftIndent=8,rightIndent=8,spaceBefore=4,spaceAfter=9)
    heading=ParagraphStyle('Heading',parent=body,fontName='BookBold',fontSize=15,leading=20,spaceBefore=12,spaceAfter=10,textColor=colors.HexColor('#182b3a'))
    subheading=ParagraphStyle('Subheading',parent=heading,fontSize=12,leading=16,spaceBefore=10,textColor=colors.HexColor('#223a4e'))
    heading.keepWithNext=True;subheading.keepWithNext=True
    small=ParagraphStyle('Small',parent=body,fontSize=8,leading=11)
    caption_style=ParagraphStyle('Caption',parent=body,fontName='BookItalic',fontSize=8.8,leading=12,textColor=colors.HexColor('#425666'),spaceBefore=2,spaceAfter=10)
    cellstyle=ParagraphStyle('Cell',parent=body,fontSize=8.2,leading=11.2,spaceAfter=3)
    headerstyle=ParagraphStyle('CellHeader',parent=cellstyle,fontName='BookBold')
    document=presentation(s,rows) if reader_copy else s.meta('document');story=[];width=A4[0]-88
    para=lambda t,style=body:AnchoredParagraph(escape(t).replace('\n','<br/>'),style)
    story.append(para(document.get('reader_title','Русский перевод') if reader_copy else document['title'],heading))
    if not reader_copy:story.append(para('Русский перевод · '+summary['state']))
    if not reader_copy:
        story.append(para('Автоматические проверки не заменяют сверку смысла. Замечания и сопоставление с оригиналом находятся в review.html. Изображения исходных страниц сохраняют схемы; их надписи требуют отдельной проверки.',small))
    if document.get('partial'):story.append(para('ПРОБНЫЙ ФРАГМЕНТ: переведены только выбранные страницы.',heading))
    has_headings=any(n['kind']=='heading' and n.get('toc_include',True) for n in document['nodes'])
    if not reader_copy or has_headings:
        story.append(para('Оглавление' if reader_copy else 'Навигация по страницам источника',heading))
        toc=TableOfContents();toc.levelStyles=[ParagraphStyle(f'TOC{i}',parent=small,leftIndent=i*14,rightIndent=32,firstLineIndent=0,spaceBefore=4) for i in range(4)]
        story.append(toc);story.append(PageBreak())
    page_map={p['page']:p for p in document['pages']}; first=True;heading_number=0
    pending_pages=[];pending_links=[]
    def append_content(flowable):
        if reader_copy:
            flowable.source_pages=tuple(pending_pages);pending_pages.clear()
        story.append(flowable)
        story.extend(pending_links);pending_links.clear()
    nodes_list=document['nodes']
    for idx,node in enumerate(nodes_list):
        kind=node['kind']
        if kind=='page':
            pn=node['page']
            if reader_copy:pending_pages.append(pn)
            else:
                if not first:story.append(PageBreak())
                p=para(f'Страница источника {pn}',heading)
                p.bookmark=f'source-page-{pn}';p.toc_title=f'Страница источника {pn}';story.append(p)
            first=False
            rec=page_map[pn]
            warnings=[f for f in rec['flags'] if f!='blank_page']
            if warnings and not reader_copy:story.append(para('Проверить: '+', '.join(warnings),small))
            for link in rec['links']:
                link_story=pending_links if reader_copy else story
                if link['kind']=='uri' and safe_url(link['uri']):
                    u=escape(link['uri'],quote=True)
                    link_story.append(Paragraph(f'<link href="{u}" color="#245b8b">{u}</link>',small))
                elif link['kind']=='page' and link['page'] in page_map:
                    label='Перейти по ссылке' if reader_copy else f'Ссылка оригинала: страница {link["page"]}'
                    link_story.append(Paragraph(f'<link href="#source-page-{link["page"]}" color="#245b8b">{label}</link>',small))
                elif not reader_copy:story.append(para('Ссылка оригинала: '+str(link),small))
        elif kind in ('image','formula'):
            if kind=='image' and not include_figures:continue
            image_source=BytesIO(image_pixmap(s,node).tobytes('png')) if node.get('source_clip') else str(s.job/node['asset'])
            img=Image(image_source)
            if kind=='formula':
                # Restore notation at a legible scale, without stretching a
                # tiny equation to the full page width.
                box=fitz.Rect(node['source_clip'])
                scale=min(width,box.width*2)/img.imageWidth
            else:scale=min(width/img.imageWidth,550/img.imageHeight)
            img.drawWidth=img.imageWidth*scale;img.drawHeight=img.imageHeight*scale
            next_node=nodes_list[idx+1] if idx+1<len(nodes_list) else None
            if next_node and next_node.get('kind')=='caption':img.keepWithNext=True
            append_content(img)
            if node.get('caption'):story.append(para(node['caption'],small))
        elif kind=='table':
            cells,col_widths,span_cmds=_table_layout(node,width,rows,cellstyle,headerstyle)
            if cells:
                pad=4 if len(col_widths)>=5 else 6
                table=AnchoredTable(cells,colWidths=col_widths,repeatRows=1,splitByRow=1,splitInRow=1)
                table.setStyle(TableStyle([('GRID',(0,0),(-1,-1),.4,colors.HexColor('#b9c5cf')),
                    ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e9eff5')),('VALIGN',(0,0),(-1,-1),'TOP'),
                    ('LEFTPADDING',(0,0),(-1,-1),pad),('RIGHTPADDING',(0,0),(-1,-1),pad)]+span_cmds))
                append_content(table);story.append(Spacer(1,10))
        else:
            text=combined(node['ids'],rows)
            if kind=='heading' and reader_copy:
                level=node.get('heading_level',2)
                if level==1 and heading_number:story.append(PageBreak())
                p=para(text,body if len(text)>300 else heading if level==1 else subheading);p.bookmark=f'heading-{heading_number}'
                if node.get('toc_include',True):p.toc_title=node.get('toc_title',navigation_title(text));p.toc_level=level-1
                append_content(p);heading_number+=1
            else:
                meta=rows[node['ids'][0]].get('meta',{}) if node.get('ids') else {}
                if kind=='heading':st=heading
                elif kind=='caption':st=caption_style
                elif meta.get('callout'):st=callout_body
                elif meta.get('mono'):st=mono_body
                elif meta.get('list_item'):st=list_body
                elif meta.get('italic'):st=italic_body
                else:st=body
                append_content(para(text,st))
    for page in pending_pages:story.append(SourceAnchor(page))
    story.extend(pending_links)
    # Retain translated source outline titles as clickable references.
    if document.get('outlines') and not reader_copy:
        story.append(PageBreak());story.append(para('Оглавление исходной книги',heading))
        for item in document['outlines']:
            title=escape(combined(item['ids'],rows))
            story.append(Paragraph(f'<link href="#source-page-{item["page"]}" color="#245b8b">{title}</link>',body))
    def footer(canvas,doc):
        canvas.saveState();canvas.setFont('Book',8);canvas.drawRightString(A4[0]-44,24,str(doc.page));canvas.restoreState()
    doc=BookDoc(str(dest),pagesize=A4,leftMargin=44,rightMargin=44,topMargin=38,bottomMargin=38,
                title=document['title'],author='Local Book Translator',keywords=(LAYOUT_KEYWORD+(' reader-no-figures' if not include_figures else '')) if reader_copy else '')
    doc.multiBuild(story,onFirstPage=footer,onLaterPages=footer)
    with fitz.open(dest) as check:
        if len(check)==0 or not any(p.get_text().strip() for p in check):raise ValueError('Empty PDF output')


def export_job(job,destination,allow_review=False,*,_lock_held=False):
    destination=Path(destination).resolve()
    with (nullcontext() if _lock_held else JobLock(job)),Store.open(job) as s:
        summary=status(job)
        s.validate()
        if destination in (Path(s.meta('source')).resolve(),(s.job/s.meta('snapshot')).resolve()):
            raise ValueError('Output must not replace the source')
        if destination.exists():raise FileExistsError('Output already exists; choose a new name')
        doc=s.meta('document')
        if destination.suffix.lower()!='.'+doc['format']:
            raise ValueError('Export uses the source format: .'+doc['format'])
        if summary['pending']:raise ValueError('Translation is incomplete; inspect review.html')
        if (summary['needs_review'] or summary['document_warnings']) and not allow_review:
            raise ValueError('Review required. Inspect report or explicitly export a draft with --allow-review')
        rows={r['id']:r for r in s.rows()};validate_coverage(doc,rows)
        destination.parent.mkdir(parents=True,exist_ok=True)
        fd,name=tempfile.mkstemp(prefix='.translation-',suffix=destination.suffix,dir=destination.parent)
        os.close(fd);tmp=Path(name)
        try:
            if doc['format']=='epub':build_epub(s,tmp,rows)
            else:build_pdf(s,tmp,rows,summary)
            if os.name=='nt':os.rename(tmp,destination)  # Windows rename fails if destination exists.
            else:os.link(tmp,destination);tmp.unlink()
        finally:
            if tmp.exists():tmp.unlink()
    write_report(job)
    return destination
