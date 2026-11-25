from collections import Counter
from pathlib import Path
import re
import statistics
import pymupdf as fitz
from .model import add_text
from .epub import extract_epub
from . import windows_ocr
from .pdf_structure import BookStyle,figure_regions,detect_running_headers_footers,is_diagram_table_false_positive,callout_boxes
from .pdf_paragraphs import reconstruct,normalize,restore_raw,MONO,starts_item

EXTRACTION_REVISION=6


def word_counts(text):
    return Counter(re.findall(r'\w+',text.casefold()))


def content_characters(text):
    return Counter(c for c in text if not c.isspace())


def table_geometry(table,data):
    """Extract proportional column widths and merged cell (colspan) metadata."""
    xs=sorted({round(c[0],1) for r in table.rows for c in r.cells if c}|{round(c[2],1) for r in table.rows for c in r.cells if c})
    # Deduplicate near-identical grid lines (within 3pt)
    grid=[]
    for x in xs:
        if not grid or x-grid[-1]>3.0:grid.append(x)
    ncols=max(1,len(grid)-1)
    if ncols>=2:
        widths=[max(8.0,grid[i+1]-grid[i]) for i in range(ncols)]
    else:
        ncols=max((len(r) for r in data),default=1)
        widths=[1.0]*ncols
    total=sum(widths) or 1.0
    col_ratios=[round(w/total,4) for w in widths]
    # Build compressed row cells + colspan list when grid lines reveal merged cells
    rows_out=[];spans_out=[]
    for r_idx,row in enumerate(table.rows):
        row_cells=data[r_idx] if r_idx<len(data) else ['']*len(row.cells)
        if len(grid)>=3:
            merged_row=[];row_spans=[];c_idx=0
            while c_idx<len(row.cells):
                cell=row.cells[c_idx];val=row_cells[c_idx] if c_idx<len(row_cells) else ''
                if cell is not None:
                    # Determine how many grid columns this bbox covers
                    x0,x1=cell[0],cell[2]
                    span_cols=sum(1 for i in range(ncols) if (grid[i]+grid[i+1])/2>=x0-2 and (grid[i]+grid[i+1])/2<=x1+2)
                    span_cols=max(1,span_cols)
                    merged_row.append(val);row_spans.append(span_cols)
                    c_idx+=span_cols
                else:
                    merged_row.append('');row_spans.append(1);c_idx+=1
            rows_out.append(merged_row);spans_out.append(row_spans)
        else:
            rows_out.append(row_cells);spans_out.append([1]*len(row_cells))
    return rows_out,col_ratios,spans_out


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
        ignored_headers=detect_running_headers_footers(doc,selected)
        for level,title,pageno in toc:
            if pageno-1 in selected:
                outlines.append({'level':level,'page':pageno,'ids':add_text(blocks,title,'heading',f'p{pn}' if False else f'p{pageno}',config)})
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
                        if is_diagram_table_false_positive(p,table): continue
                        table_data=native_table_cells(p,table,text_dict)
                        if table_data is None:
                            flags.append('table_detection_failed')
                            continue
                        rows_out,col_ratios,spans_out=table_geometry(table,table_data)
                        tables.append((fitz.Rect(table.bbox),rows_out,col_ratios,spans_out))
                except Exception: flags.append('table_detection_failed')
            items=[]
            # Preserve graphics as a source-page facsimile, with translated text alongside.
            # This also preserves vector arrows, equations and text embedded in illustrations.
            if images or drawings:
                flags.append('figure_labels_review' if not tables else 'layout_review')
                nodes.append({'kind':'image','role':'page_facsimile','asset':preview,'page':pn,'caption':f'Оригинал страницы {pn}: графика и расположение элементов'})
            table_rects=[rect for rect,_,_,_ in tables]
            page_ignored=ignored_headers.get(index,[])
            callouts=callout_boxes(p,exclude_rects=table_rects)
            # Keep actual illustrations separately (excluding accepted tables and callouts), absorbing diagram-internal labels.
            fig_boxes=figure_regions(p,exclude_rects=table_rects+callouts,ignored_rects=page_ignored)
            for number,box in enumerate(fig_boxes):
                asset=f'assets/figure-{pn:04}-{number:03}.png'
                p.get_pixmap(clip=box,dpi=150,alpha=False).save(job/asset)
                items.append((box.y0,box.x0,{'kind':'image','role':'figure','asset':asset,'page':pn,'caption':''}))
            for rect,data,col_ratios,spans_out in tables:
                cells=[]
                for row in data:
                    cells.append([add_text(blocks,cell or '', 'table_cell',f'p{pn}',config,section=section) for cell in row])
                items.append((rect.y0,rect.x0,{'kind':'table','cells':cells,'col_ratios':col_ratios,'cell_spans':spans_out,'page':pn}))
                flags.append('table_structure_review')
            sizes=[span['size'] for b in text_dict['blocks'] if b['type']==0 for line in b['lines'] for span in line['spans']]
            base=book_style.body
            page_text=[];excluded_text=[]
            def _span_excluded(span_box):
                c=(span_box.tl+span_box.br)/2
                if any(c in rect for rect in table_rects):return 'table'
                if any(c in rect for rect in fig_boxes):return 'figure'
                if any(c in rect for rect in page_ignored):return 'header'
                return None
            for block in text_dict['blocks']:
                if block['type']!=0: continue
                lines=[];span_sizes=[];block_spans=[]
                for line in block['lines']:
                    spans=[];excl_spans=[]
                    for span in line['spans']:
                        box=fitz.Rect(span['bbox']);why=_span_excluded(box)
                        if why is not None:
                            if why in ('figure','header'):excl_spans.append(span['text'])
                            continue
                        spans.append(span['text']);span_sizes.append(span['size']);block_spans.append(span)
                    if excl_spans:
                        excl_line=''.join(excl_spans).strip()
                        if excl_line:excluded_text.append(excl_line)
                    if spans: lines.append(''.join(spans))
                if not lines: continue
                # Do not guess away hyphens or running headers; retain for comparison.
                text='\n'.join(lines).strip()
                if not text: continue
                page_text.append(text)
                kind='heading' if span_sizes and max(span_sizes)>base*1.22 and len(text)<250 else 'text'
                if re.match(r'(?i)^(figure|table)\s+\d',text): kind='caption'
                # Use accepted spans only: table cells, diagram labels, and running headers are already handled above.
                accepted={'lines':[]}
                for line in block['lines']:
                    spans=[span for span in line['spans'] if _span_excluded(fitz.Rect(span['bbox'])) is None]
                    if spans:accepted['lines'].append(dict(line,spans=spans))
                for group in book_style.groups(accepted):
                    value=group['text'];level=group['heading_level']
                    is_cap=bool(re.match(r'(?i)^(?:figure|fig\.?|table|рисунок|рис\.?|таблица)\s+\d',value))
                    group_kind='caption' if (kind=='caption' or is_cap) else 'heading' if level else 'text'
                    gbox=fitz.Rect(group['bbox']);g_center=(gbox.tl+gbox.br)/2
                    in_callout=any(cb.contains(g_center) for cb in callouts)
                    g_spans=[s for l in accepted['lines'] for s in l['spans'] if gbox.intersects(fitz.Rect(s['bbox']))]
                    total_chars=sum(max(1,len(s['text'].strip())) for s in g_spans) or 1
                    italic_chars=sum(len(s['text'].strip()) for s in g_spans if (s.get('flags',0)&2) or 'italic' in s.get('font','').lower() or 'oblique' in s.get('font','').lower())
                    is_italic=italic_chars>=total_chars*0.85
                    item={'kind':group_kind,'page':pn,'text':value,'bbox':group['bbox'],'lines':group['source_lines'],
                          'callout':in_callout,'italic':is_italic,'list_item':starts_item(value)}
                    if level and group_kind=='heading':item['heading_level']=level
                    items.append((group['bbox'][1],group['bbox'][0],item))
            for ordinal,item in enumerate(reconstruct([item for _,_,item in sorted(items,key=lambda x:(x[0],x[1]))])):
                if 'text' in item:
                    paragraph_raw=item.pop('text');lines=item.pop('lines');bbox=item.pop('bbox')
                    in_callout=item.pop('callout',False);is_italic=item.pop('italic',False);is_list=item.pop('list_item',False)
                    literal=any(MONO.search(line.get('font','')) for line in lines)
                    value,edits=normalize(paragraph_raw,literal=literal)
                    restore_raw(value,paragraph_raw,edits)
                    ids=add_text(blocks,value,item['kind'],f'p{pn}',config,preserve_whitespace=literal,section=section,bbox=bbox,context=value[:1600],
                        paragraph_id=f'p{pn}-para{ordinal}',raw_source=paragraph_raw,normalized_source=value,
                        normalization_edits=edits,source_lines=lines,callout=in_callout,italic=is_italic,list_item=is_list,mono=literal)
                    item['ids']=ids
                nodes.append(item)
            rebuilt=' '.join(page_text)+' '+' '.join(c or '' for _,data,_,_ in tables for row in data for c in row)+' '+' '.join(excluded_text)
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
