from collections import Counter
from pathlib import Path
import re
import statistics
import pymupdf as fitz
from .model import add_text
from .epub import extract_epub
from . import windows_ocr
from .pdf_structure import BookStyle,figure_regions
from .pdf_paragraphs import reconstruct,normalize,restore_raw,MONO

EXTRACTION_REVISION=5


def word_counts(text):
    return Counter(re.findall(r'\w+',text.casefold()))


def content_characters(text):
    return Counter(c for c in text if not c.isspace())


def native_table_cells(page,table,text_dict):
    """Trust PDF text, not the table engine's re-tokenized character stream.

    Reject incomplete/overlapping cells and cuts through words. The caller then
    keeps the ordinary text and page facsimile instead of deleting the table bbox.
    """
    rect=fitz.Rect(table.bbox)
    for block in text_dict['blocks']:
        for line in block.get('lines',[]):
            for span in line['spans']:
                box=fitz.Rect(span['bbox'])
                # Clipped text alone cannot reveal the suffix that clipping lost.
                # Avoid deleting whole spans crossing either side of the bbox.
                if span['text'].strip() and rect.intersects(box) and not rect.contains(box):return None
    data=[[page.get_text('text',clip=cell,sort=False).strip() if cell else ''
           for cell in row.cells] for row in table.rows]
    native=page.get_text('text',clip=table.bbox,sort=False)
    rebuilt='\n'.join(cell for row in data for cell in row)
    if word_counts(native)!=word_counts(rebuilt) or content_characters(native)!=content_characters(rebuilt):return None
    return data


def extract(source, job, config, pages=None):
    source=Path(source);job=Path(job)
    if source.suffix.lower()=='.epub':
        if pages: raise ValueError('Page selection applies to PDF only')
        return extract_epub(source,job,config)
    if source.suffix.lower()!='.pdf': raise ValueError('Expected PDF or EPUB')
    return extract_pdf(source,job,config,pages)


def extract_pdf(source, job, config, pages=None):
    assets=job/'assets';assets.mkdir(exist_ok=True)
    blocks=[];nodes=[];page_records=[];outlines=[]
    with fitz.open(source) as doc:
        source_pages=len(doc)
        if doc.needs_pass: raise ValueError('Encrypted PDF: provide an unlocked copy')
        selected=list(range(len(doc))) if pages is None else sorted(set(pages))
        if not selected or any(p<0 or p>=len(doc) for p in selected): raise ValueError('Page selection outside document')
        toc=doc.get_toc()
        book_style=BookStyle(doc)
        for level,title,pageno in toc:
            if pageno-1 in selected:
                outlines.append({'level':level,'page':pageno,'ids':add_text(blocks,title,'heading',f'p{pageno}',config)})
        for index in selected:
            p=doc[index];pn=index+1;flags=[];preview=f'assets/page-{pn:04}.png'
            p.get_pixmap(dpi=110,alpha=False).save(job/preview)
            # sort=True in plain-text output can JOIN words on styled PDF lines.
            # Native text is the independent coverage source; structured blocks
            # below retain their own reading-order/layout handling.
            raw=p.get_text('text',sort=False)
            tp=None;ocr_dict=None;ocr_engine=None;ocr_error=None
            images=p.get_image_info()
            drawings=p.get_drawings()
            if len(raw.strip())<15 and images:
                if config.ocr:
                    try:
                        tp=p.get_textpage_ocr(language=config.ocr_language,dpi=200,full=True)
                        raw=p.get_text('text',textpage=tp,sort=False)
                        if not raw.strip():raise ValueError('OCR returned no text')
                        flags.append('ocr_review')
                        ocr_engine='tesseract'
                    except Exception:
                        tp=None
                        try:
                            ocr_image=job/f'assets/ocr-{pn:04}.png'
                            dpi=min(200,max(1,int(2400*72/max(p.rect.width,p.rect.height))))
                            p.get_pixmap(dpi=dpi,alpha=False).save(ocr_image)
                            recognized=windows_ocr.recognize(ocr_image,config.ocr_language)
                            ocr_dict=windows_ocr.text_dictionary(recognized,p.rect)
                            raw='\n'.join(line['text'] for line in recognized['lines']).strip()
                            if not raw:raise ValueError('OCR returned no text')
                            flags.append('ocr_review');ocr_engine='windows'
                        except Exception as error:
                            ocr_dict=None;flags.append('ocr_unavailable');ocr_error=str(error)[:300]
                else: flags.append('ocr_required')
            if not raw.strip() and not images and not drawings: flags.append('blank_page')
            links=[]
            for link in p.get_links():
                if link['kind']==fitz.LINK_URI: links.append({'kind':'uri','uri':link.get('uri','')})
                elif link['kind']==fitz.LINK_GOTO: links.append({'kind':'page','page':link.get('page',-1)+1})
                else: flags.append('unsupported_link')
            rec={'page':pn,'preview':preview,'flags':flags,'links':links}
            if ocr_engine:rec['ocr_engine']=ocr_engine
            if ocr_error:rec['ocr_error']=ocr_error
            page_records.append(rec)
            nodes.append({'kind':'page','page':pn})
            section=next((title for _,title,page in reversed(toc) if page<=pn),'')
            text_dict=ocr_dict if ocr_dict is not None else p.get_text('dict',textpage=tp,sort=True)
            tables=[]
            if tp is None and ocr_dict is None:
                try:
                    for table in p.find_tables().tables:
                        if table.row_count<2 or table.col_count<2: continue
                        table_data=native_table_cells(p,table,text_dict)
                        if table_data is None:
                            flags.append('table_detection_failed')
                            continue
                        tables.append((fitz.Rect(table.bbox),table_data))
                except Exception: flags.append('table_detection_failed')
            items=[]
            # Preserve graphics as a source-page facsimile, with translated text alongside.
            # This also preserves vector arrows, equations and text embedded in illustrations.
            if images or drawings:
                flags.append('figure_labels_review' if not tables else 'layout_review')
                nodes.append({'kind':'image','role':'page_facsimile','asset':preview,'page':pn,'caption':f'Оригинал страницы {pn}: графика и расположение элементов'})
            # Keep actual raster illustrations separately, never a scan of a whole page.
            for number,box in enumerate(figure_regions(p)):
                asset=f'assets/figure-{pn:04}-{number:03}.png'
                p.get_pixmap(clip=box,dpi=150,alpha=False).save(job/asset)
                items.append((box.y0,box.x0,{'kind':'image','role':'figure','asset':asset,'page':pn,'caption':''}))
            for rect,data in tables:
                cells=[]
                for row in data:
                    cells.append([add_text(blocks,cell or '', 'table_cell',f'p{pn}',config,section=section) for cell in row])
                items.append((rect.y0,rect.x0,{'kind':'table','cells':cells,'page':pn}))
                flags.append('table_structure_review')
            sizes=[span['size'] for b in text_dict['blocks'] if b['type']==0 for line in b['lines'] for span in line['spans']]
            base=book_style.body
            page_text=[]
            for block in text_dict['blocks']:
                if block['type']!=0: continue
                lines=[];span_sizes=[]
                for line in block['lines']:
                    spans=[]
                    for span in line['spans']:
                        box=fitz.Rect(span['bbox']);center=(box.tl+box.br)/2
                        if any(center in rect for rect,_ in tables): continue
                        spans.append(span['text']);span_sizes.append(span['size'])
                    if spans: lines.append(''.join(spans))
                if not lines: continue
                # Do not guess away hyphens or running headers; retain for comparison.
                text='\n'.join(lines).strip()
                if not text: continue
                page_text.append(text)
                kind='heading' if span_sizes and max(span_sizes)>base*1.22 and len(text)<250 else 'text'
                if re.match(r'(?i)^(figure|table)\s+\d',text): kind='caption'
                # Use accepted spans only: table cells are already represented above.
                accepted={'lines':[]}
                for line in block['lines']:
                    spans=[span for span in line['spans'] if not any((fitz.Rect(span['bbox']).tl+fitz.Rect(span['bbox']).br)/2 in rect for rect,_ in tables)]
                    if spans:accepted['lines'].append(dict(line,spans=spans))
                for group in book_style.groups(accepted):
                    value=group['text'];level=group['heading_level'];group_kind='heading' if level else 'caption' if kind=='caption' else 'text'
                    item={'kind':group_kind,'page':pn,'text':value,'bbox':group['bbox'],'lines':group['source_lines']}
                    if level:item['heading_level']=level
                    items.append((group['bbox'][1],group['bbox'][0],item))
            for ordinal,item in enumerate(reconstruct([item for _,_,item in sorted(items,key=lambda x:(x[0],x[1]))])):
                if 'text' in item:
                    paragraph_raw=item.pop('text');lines=item.pop('lines');bbox=item.pop('bbox')
                    literal=any(MONO.search(line.get('font','')) for line in lines)
                    value,edits=normalize(paragraph_raw,literal=literal)
                    restore_raw(value,paragraph_raw,edits)
                    ids=add_text(blocks,value,item['kind'],f'p{pn}',config,preserve_whitespace=literal,section=section,bbox=bbox,context=value[:1600],
                        paragraph_id=f'p{pn}-para{ordinal}',raw_source=paragraph_raw,normalized_source=value,
                        normalization_edits=edits,source_lines=lines)
                    item['ids']=ids
                nodes.append(item)
            rebuilt=' '.join(page_text)+' '+' '.join(c or '' for _,data in tables for row in data for c in row)
            if word_counts(raw)-word_counts(rebuilt) or content_characters(raw)-content_characters(rebuilt):
                flags.append('extraction_text_mismatch')
            # Two parallel text columns can interleave when sorted by y. Explicitly request review.
            text_boxes=[b['bbox'] for b in text_dict['blocks'] if b['type']==0]
            if any(a[2]<b[0] and min(a[3],b[3])-max(a[1],b[1])>20 for a in text_boxes for b in text_boxes):
                flags.append('reading_order_review')
            rec['flags']=sorted(set(flags))
    return {'format':'pdf','title':source.stem,'nodes':nodes,'pages':page_records,
            'outlines':outlines,'source_pages':source_pages,
            'selected_pages':[p+1 for p in selected],'partial':pages is not None,'flags':[]},blocks
