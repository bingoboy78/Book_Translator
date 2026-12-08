"""Source-backed PDF presentation, independent of saved translation checkpoints."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import re
import pymupdf as fitz

from .pdf_paragraphs import MONO

LAYOUT_KEYWORD='booktranslate-reader-v2'


def key(text):return ''.join(c.casefold() for c in text if c.isalnum())


def navigation_title(text):
    text=' '.join(text.split())
    return text if len(text)<=180 else text[:177].rsplit(' ',1)[0]+'…'


_CAPTION_RE=re.compile(r'(?i)^\s*(?:figure|fig\.?|table|рисунок|рис\.?|таблица)\s+\d')
_STRICT_CAPTION_RE=re.compile(r'(?i)^\s*(?:figure|fig\.?|table|рисунок|рис\.?|таблица)\s+\d+(?:[.-]\d+)*\s*[.:](?:\s|$)')


def detect_running_headers_footers(pdf,selected):
    """Detect repeating page headers/footers and standalone page numbers across >=5 pages."""
    if len(selected)<5:return {}
    buckets={}
    candidates=[]
    for index in selected:
        page=pdf[index];h=page.rect.height
        for block in page.get_text('dict')['blocks']:
            if block['type']!=0:continue
            for line in block.get('lines',[]):
                txt=''.join(s['text'] for s in line['spans']).strip()
                if not txt or len(txt)>120:continue
                box=line['bbox']
                zone='top' if box[1]<h*0.075 else 'bot' if box[3]>h*0.925 else None
                if not zone:continue
                norm=re.sub(r'\s+',' ',re.sub(r'\d+','#',txt)).strip()
                buckets.setdefault((zone,norm),set()).add(index)
                candidates.append((index,zone,norm,txt,box))
    threshold=3
    ignored={}
    for index,zone,norm,txt,box in candidates:
        is_page_num=bool(re.fullmatch(r'\d{1,4}',txt)) and (zone=='top' or zone=='bot')
        if len(buckets.get((zone,norm),()))>=threshold or (is_page_num and len(buckets.get((zone,'#'),()))>=2):
            ignored.setdefault(index,[]).append(fitz.Rect(box))
    return ignored


def is_diagram_table_false_positive(page,table):
    """Reject vector diagrams misdetected as tables by PyMuPDF's line detector."""
    rect=fitz.Rect(table.bbox)
    drawings=[d for d in page.get_drawings() if fitz.Rect(d['rect']).intersects(rect+(-2,-2,2,2))]
    has_curves_or_arrows=any(
        item[0]=='c' or (item[0]=='l' and abs(item[1].x-item[2].x)>3 and abs(item[1].y-item[2].y)>3)
        for d in drawings for item in d['items']
    )
    if has_curves_or_arrows:return True
    # Check for Figure caption immediately below (or above) with no Table caption nearby
    fig_near=False;tab_near=False
    for block in page.get_text('dict')['blocks']:
        if block['type']!=0:continue
        b=fitz.Rect(block['bbox'])
        if b.x1<rect.x0-30 or b.x0>rect.x1+30:continue
        if not (-35<=b.y0-rect.y1<=40 or -35<=rect.y0-b.y1<=35):continue
        txt=' '.join(''.join(s['text'] for s in l['spans']) for l in block['lines']).strip()
        if re.match(r'(?i)^(?:figure|fig\.?|рисунок|рис\.?)\s+\d',txt):fig_near=True
        if re.match(r'(?i)^(?:table|таблица)\s+\d',txt):tab_near=True
    if fig_near and not tab_near:return True
    total=sum(len(r.cells) for r in table.rows)
    empty=sum(1 for r in table.rows for c in r.cells if c is None)
    if total>=9 and empty>total*0.45 and fig_near:return True
    return False


def callout_boxes(page,exclude_rects=()):
    """Detect bordered/shaded prose boxes and multi-band callouts rather than diagrams."""
    pw,ph=page.rect.width,page.rect.height
    drawings=page.get_drawings()
    # Drawings that have curves or diagonal lines belong to diagrams, not callout frames.
    diagram_prims=[fitz.Rect(d['rect']) for d in drawings if any(
        item[0]=='c' or (item[0]=='l' and abs(item[1].x-item[2].x)>3 and abs(item[1].y-item[2].y)>3)
        for item in d['items'])]
    text_lines=[]
    for b in page.get_text('dict')['blocks']:
        if b['type']!=0:continue
        for l in b['lines']:
            lb=fitz.Rect(l['bbox']);txt=''.join(s['text'] for s in l['spans']).strip()
            if txt:text_lines.append((lb,txt))
    boxes=[]
    img_rects=[fitz.Rect(i['bbox']) for i in page.get_image_info()]
    caption_rects=[]
    for b in page.get_text('dict')['blocks']:
        if b['type']!=0:continue
        txt=' '.join(''.join(s['text'] for s in l['spans']).strip() for l in b['lines']).strip()
        if _STRICT_CAPTION_RE.match(txt):caption_rects.append(fitz.Rect(b['bbox']))
    for d in drawings:
        r=fitz.Rect(d['rect'])
        if r.width<pw*0.42 or r.height<14 or r.get_area()>=pw*ph*0.65:continue
        if any(r.intersects(ex) for ex in exclude_rects):continue
        if any(r.intersects(dp) for dp in diagram_prims):continue
        if any(r.intersects(ir) for ir in img_rects):continue
        if any(min(r.x1,cr.x1)-max(r.x0,cr.x0)>20 and (-4<=cr.y0-r.y1<=28 or -4<=r.y0-cr.y1<=28) for cr in caption_rects):continue
        lines_inside=[txt for lb,txt in text_lines if r.contains((lb.tl+lb.br)/2)]
        words=sum(len(t.split()) for t in lines_inside)
        if words>=3 and len(lines_inside)>=1:
            boxes.append(r)
    # Merge vertically adjacent/overlapping callout bands of matching width
    merged=[]
    for box in sorted(boxes,key=lambda b:(b.y0,b.x0)):
        if merged and abs(merged[-1].x0-box.x0)<=12 and abs(merged[-1].x1-box.x1)<=12 and box.y0<=merged[-1].y1+8:
            merged[-1]|=box
        else:
            merged.append(box)
    return merged


def figure_regions(page,exclude_rects=(),ignored_rects=()):
    """Capture complete raster/vector diagrams including internal text labels."""
    pw,ph=page.rect.width,page.rect.height
    page_area=page.rect.get_area()
    text_dict=page.get_text('dict')
    words=page.get_text('words')
    # Collect short label lines eligible to be absorbed into diagrams (never tear off lines from wide prose paragraphs)
    label_lines=[]
    for b in text_dict['blocks']:
        if b['type']!=0:continue
        b_rect=fitz.Rect(b['bbox'])
        wide_prose=len(b['lines'])>=2 and b_rect.width>=pw*0.5 and sum(len(''.join(s['text'] for s in ln['spans']).split()) for ln in b['lines'])>12
        if wide_prose:continue
        for l in b['lines']:
            lb=fitz.Rect(l['bbox'])
            txt=''.join(s['text'] for s in l['spans']).strip()
            if not txt:continue
            if any(lb.intersects(ig) for ig in ignored_rects):continue
            if _CAPTION_RE.match(txt):continue
            label_lines.append((lb,txt))

    boxes=[]
    for i in page.get_image_info():
        ir=fitz.Rect(i['bbox'])
        boxes.append((ir,ir.width>=22 or ir.height>=22,True,False))
    for drawing in page.get_drawings():
        box=fitz.Rect(drawing['rect'])
        if box.get_area()>=page_area*0.85:continue
        if any((box&ex).get_area()>max(1,box.get_area())*0.5 for ex in exclude_rects):continue
        colored=drawing.get('fill') is not None and any(c<0.92 for c in drawing['fill'])
        curved=any(item[0]=='c' or (item[0]=='l' and abs(item[1].x-item[2].x)>3 and abs(item[1].y-item[2].y)>3) for item in drawing['items'])
        rectangle=any(item[0]=='re' and item[1].width>8 and item[1].height>8 for item in drawing['items'])
        line_seg=any(item[0]=='l' and (abs(item[1].x-item[2].x)>8 or abs(item[1].y-item[2].y)>8) for item in drawing['items'])
        tiny=box.width<=12 and box.height<=12
        thin_filled=(not curved and not line_seg and (box.height<=3 or box.width<=3))
        elig=(colored or curved or rectangle or line_seg) and not tiny and not thin_filled
        boxes.append((box+(-1,-1,1,1),elig,False,elig))
    boxes=[(b&page.rect,eligible,is_img,has_drw) for b,eligible,is_img,has_drw in boxes if b.get_area()<page_area*0.85]
    # Merge nearby graphic primitives (14pt bridge handles fragmented diagram shapes around labels)
    merged=[]
    for box,eligible,is_img,has_drw in boxes:
        changed=True
        while changed:
            changed=False
            for i,(other,o_elig,o_img,o_drw) in enumerate(merged):
                if (box+(-14,-14,14,14)).intersects(other):
                    merged.pop(i);box|=other;eligible=eligible or o_elig;is_img=is_img or o_img;has_drw=has_drw or o_drw;changed=True;break
        merged.append((box,eligible,is_img,has_drw))

    # Expand each candidate diagram to include internal/enclosed label lines, then re-merge if bridged
    expanded=[]
    for box,eligible,is_img,has_drw in merged:
        if not eligible or (box.width<24 and box.height<24):continue
        if any((box&ex).get_area()>max(1,box.get_area())*0.6 for ex in exclude_rects):continue
        # Only absorb labels truly inside the figure or short adjacent chart labels; never swallow side-by-side prose lines
        changed=True
        while changed:
            changed=False
            probe=box+(-8,-8,8,8)
            for lb,txt in label_lines:
                if box.contains(lb):continue
                if not probe.intersects(lb) or lb.width>=pw*0.65 or len(txt.split())>12:continue
                if any(lb.intersects(ex) for ex in exclude_rects):continue
                lb_area=max(1.0,lb.get_area())
                inside=(box&lb).get_area()/lb_area>=0.5
                if not inside:
                    if not has_drw and box.width<150 and box.height<150:continue
                    if not ((len(txt.split())<=5 and lb.width<=120) or (lb.x0>=box.x0-16 and lb.x1<=box.x1+16)):continue
                box|=lb;changed=True
        expanded.append((box&page.rect,is_img))

    final=[]
    for box,is_img in expanded:
        changed=True
        while changed:
            changed=False
            for i,(other,o_img) in enumerate(final):
                if (box+(-8,-8,8,8)).intersects(other):
                    final.pop(i);box|=other;is_img=is_img or o_img;changed=True;break
        final.append((box,is_img))

    def region_ok(box,is_img):
        if (box.width<24 and box.height<24) or (not is_img and (box.width<24 or box.height<24)) or box.width<=5 or box.height<=5 or box.get_area()>=page_area*0.85:return False
        if any((box&ex).get_area()>max(1,box.get_area())*0.5 for ex in exclude_rects):return False
        if is_img:return True
        # Count graphic primitives inside this region; single border/rule around long prose is not a diagram
        prims=[d for d in page.get_drawings() if fitz.Rect(d['rect']).intersects(box) and fitz.Rect(d['rect']).get_area()<page_area*0.85]
        has_curves=any(item[0]=='c' or (item[0]=='l' and abs(item[1].x-item[2].x)>3 and abs(item[1].y-item[2].y)>3) for d in prims for item in d['items'])
        has_fill=any(d.get('fill') is not None and any(c<0.92 for c in d['fill']) for d in prims)
        only_horiz=prims and all(abs(d['rect'][3]-d['rect'][1])<=3 for d in prims)
        only_vert=prims and all(abs(d['rect'][2]-d['rect'][0])<=3 for d in prims)
        if only_horiz or only_vert:return False
        contained=[w for w in words if fitz.Rect(w[:4]).get_area() and (fitz.Rect(w[:4])&box).get_area()/fitz.Rect(w[:4]).get_area()>0.7]
        if not has_curves and len(prims)<=2 and len(contained)>18:return False
        if not has_curves and box.width>=pw*0.42 and len(contained)>=3 and len(prims)<=2:return False
        if box.width<=20 and box.height<=20 and not has_curves and not contained:return False
        if len(prims)<2 and not has_curves and not has_fill:return False
        if box.get_area()>page_area*0.72 and len(contained)>160:return False
        return True

    return [b for b,is_img in final if region_ok(b,is_img)]


def attach_visual_captions(page,boxes,ignored_rects=()):
    """Expand visual boxes (figures, charts, tables) to absorb their adjacent Figure/Table caption."""
    if not boxes:return []
    blocks=[]
    for b in page.get_text('dict')['blocks']:
        if b['type']!=0:continue
        rect=fitz.Rect(b['bbox'])
        if any(rect.intersects(ig) for ig in ignored_rects):continue
        txt=' '.join(''.join(s['text'] for s in l['spans']).strip() for l in b['lines']).strip()
        if _STRICT_CAPTION_RE.match(txt):blocks.append(rect)
    result=[fitz.Rect(b) for b in boxes]
    for cap in blocks:
        best_idx=None;best_gap=1e9
        for idx,box in enumerate(result):
            # Caption is directly above or below the figure/table and overlaps horizontally (or shares left edge)
            horiz_ok=(min(cap.x1,box.x1)-max(cap.x0,box.x0)>20) or (cap.x0<=box.x0+40 and cap.x1>=box.x0)
            if not horiz_ok:continue
            gap_below=cap.y0-box.y1
            gap_above=box.y0-cap.y1
            if -6<=gap_below<=28 and abs(gap_below)<best_gap:
                best_gap=abs(gap_below);best_idx=idx
            elif -6<=gap_above<=28 and abs(gap_above)<best_gap:
                best_gap=abs(gap_above);best_idx=idx
        if best_idx is not None:
            result[best_idx]=(result[best_idx]|cap)&page.rect
    # Re-merge any boxes that now overlap after caption attachment
    merged=[]
    for box in result:
        changed=True
        while changed:
            changed=False
            for i,other in enumerate(merged):
                if box.intersects(other):
                    merged.pop(i);box|=other;changed=True;break
        merged.append(box)
    return merged


def image_pixmap(store,node):
    if node.get('source_clip'):
        with fitz.open(Path(store.job)/'source.pdf') as pdf:
            return pdf[node['page']-1].get_pixmap(clip=fitz.Rect(node['source_clip']),
                dpi=450 if node['kind']=='formula' else 150,alpha=False)
    return fitz.Pixmap(str(Path(store.job)/node['asset']))


class BookStyle:
    def __init__(self,pdf):
        sizes=Counter()
        for page in pdf:
            for block in page.get_text('dict')['blocks']:
                for line in block.get('lines',[]):
                    for span in line['spans']:
                        sizes[round(span['size'],1)]+=len(re.sub(r'\W','',span['text']))
        self.body=sizes.most_common(1)[0][0] if sizes else 11

    def level(self,text,spans,*,line=False):
        if not spans or len(text.strip())<3 or len(text)>300 or not any(c.isalpha() for c in text):return None
        weights=[max(1,len(s['text'].strip())) for s in spans]
        size=sum(s['size']*w for s,w in zip(spans,weights))/sum(weights)
        bold=sum(w for s,w in zip(spans,weights) if s.get('flags',0)&16 or 'bold' in s.get('font','').lower())/sum(weights)
        if not line and size<self.body*1.45:
            if len(text)>180 or text.rstrip().endswith(('.', '!', '…', ',', '”', '"')):return None
            if re.match(r'^\s*\d+[.)]\s',text) and len(text.split())>6:return None
        if size>=self.body*1.12:return 1 if size>=self.body*1.45 else 2
        if bold>=.75 and size>=self.body*.98 and len(text)<180 and (line or len(text.split())<=12):return 2
        return None

    def groups(self,block):
        """Split headings from prose even when PDF stores them in one block."""
        from .pdf_paragraphs import line_break
        result=[]
        for line in block.get('lines',[]):
            spans=line['spans'];text=''.join(s['text'] for s in spans)
            if not text.strip():continue
            bbox=line.get('bbox')
            if bbox is None:
                box=fitz.Rect(spans[0]['bbox'])
                for span in spans[1:]:box|=fitz.Rect(span['bbox'])
                bbox=list(box)
            level=self.level(text,spans,line=True)
            main=max(spans,key=lambda s:len(s['text'].strip()))
            record={'text':text,'bbox':list(bbox),'font':main.get('font',''),'size':main['size']}
            separate=bool(result and level is None and line_break(result[-1]['source_lines'][-1],record))
            if result and result[-1]['heading_level']==level and not separate:
                item=result[-1];item['text']+='\n'+text;item['bbox']=list(fitz.Rect(item['bbox'])|fitz.Rect(bbox));item['_spans'].extend(spans);item['source_lines'].append(record)
            else:result.append({'text':text,'bbox':list(bbox),'heading_level':level,'_spans':list(spans),'source_lines':[record]})
        for group in result:group['heading_level']=self.level(group['text'],group.pop('_spans'))
        return result


def publication_images(document):
    previews={p.get('preview') for p in document.get('pages',[])}
    return [n for n in document['nodes'] if n['kind']=='image' and n.get('asset') not in previews and n.get('role')!='page_facsimile']


def presentation(store,rows):
    """Reclassify old nodes without changing IDs, source strings or translations."""
    doc=deepcopy(store.meta('document'));nodes=doc['nodes']
    source=Path(store.job)/'source.pdf';legacy_figures={}
    if source.is_file():
        with fitz.open(source) as pdf:
            style=BookStyle(pdf);cache={}
            figure_pages={n['page'] for n in publication_images(doc)}
            for n in nodes:
                if n['kind']=='image' and n['page'] not in figure_pages and n.get('asset') in {p.get('preview') for p in doc['pages']}:
                    legacy_figures[n['page']]=[{'kind':'image','role':'figure','page':n['page'],'source_clip':list(box),'caption':''} for box in figure_regions(pdf[n['page']-1])]
            for node in nodes:
                if node['kind'] not in ('text','heading'):continue
                page=node['page'];parts=[rows[bid] for bid in node['ids']]
                text=' '.join(p['source'] for p in parts)
                meta=parts[0].get('meta',{})
                if isinstance(meta,str):
                    import json
                    meta=json.loads(meta)
                bbox=meta.get('bbox');spans=[]
                if bbox and 1<=page<=len(pdf):
                    if page not in cache:cache[page]=pdf[page-1].get_text('dict')['blocks']
                    box=fitz.Rect(bbox)
                    for block in cache[page]:
                        for line in block.get('lines',[]):
                            for span in line['spans']:
                                rect=fitz.Rect(span['bbox'])
                                if rect.get_area() and (rect&box).get_area()/rect.get_area()>.7:spans.append(span)
                level=node.get('heading_level') or style.level(text,spans)
                if spans or node.get('heading_level'):
                    node['kind']='heading' if level else 'text'
                if node['kind']=='heading':node['heading_level']=level or 2
                if spans and meta.get('mono'):
                    tot_c=sum(max(1,len(s['text'].strip())) for s in spans) or 1
                    mono_c=sum(len(s['text'].strip()) for s in spans if MONO.search(s.get('font','')))
                    if mono_c<tot_c*0.7:node['mono_override']=False
                if spans:
                    tot_c=sum(max(1,len(s['text'].strip())) for s in spans) or 1
                    node['_avg_sz']=sum(s['size']*max(1,len(s['text'].strip())) for s in spans)/tot_c
                if bbox:node['_bbox']=bbox
    # Bind actual source bookmarks to their visible heading, including split lines.
    removed=set();insertions={}
    for outline in doc.get('outlines',[]):
        source_title=' '.join(rows[bid]['source'] for bid in outline['ids']);target=key(source_title)
        candidates=[i for i,n in enumerate(nodes) if n.get('page')==outline['page'] and n['kind'] in ('text','heading')]
        match=None
        for start in range(len(candidates)):
            group=[];joined=''
            for index in candidates[start:start+6]:
                if group and index!=group[-1]+1:break
                group.append(index);joined+=''.join(rows[bid]['source'] for bid in nodes[index]['ids'])
                if key(joined)==target:match=group;break
                if len(key(joined))>len(target):break
            if match:break
        title=' '.join(rows[bid]['translation'] for bid in outline['ids'])
        if match and not set(match)&removed and len(title)<=180:
            first=nodes[match[0]];first['ids']=[bid for index in match for bid in nodes[index]['ids']]
            first.update(kind='heading',heading_level=max(1,min(4,outline.get('level',1))),toc_title=navigation_title(title))
            removed.update(match[1:])
        else:
            insertions.setdefault(outline['page'],[]).append({'kind':'heading','ids':outline['ids'],
                'page':outline['page'],'heading_level':max(1,min(4,outline.get('level',1))),'toc_title':navigation_title(title)})
    visible_images={id(n) for n in publication_images(doc)};result=[]
    front_names={'titlepage','copyright','contents','tableofcontents','dedication','cover'}
    main_pages=[o['page'] for o in doc.get('outlines',[]) if key(' '.join(rows[i]['source'] for i in o['ids'])) not in front_names]
    start_main=min(main_pages) if main_pages else min((o['page'] for o in doc.get('outlines',[])),default=0)
    notes_pages=[o['page'] for o in doc.get('outlines',[]) if key(' '.join(rows[i]['source'] for i in o['ids'])) in ('notes','endnotes','references','bibliography')]
    for index,node in enumerate(nodes):
        if index in removed:continue
        if notes_pages and node.get('page',0)>=min(notes_pages) and node['kind']=='heading' and not node.get('toc_title'):
            node['kind']='text'
        if node['kind']=='heading' and not node.get('toc_title') and node.get('page',0)<start_main:
            node['toc_include']=False
        if node['kind']=='image' and id(node) not in visible_images:
            result.extend(legacy_figures.pop(node['page'],[]));continue
        if node['kind']=='image' and id(node) in visible_images and node.get('asset') and not node.get('source_clip'):
            asset_path=Path(store.job)/node['asset']
            if asset_path.is_file():
                pix=fitz.Pixmap(str(asset_path))
                if pix.width<45 and pix.height<45:continue
        result.append(node)
        if node['kind']=='page':result.extend(insertions.pop(node['page'],[]))
    joined=[]
    for node in result:
        if joined and node['kind']=='heading' and not node.get('toc_title'):
            prior=joined[-1]
            if prior['kind']=='heading' and not prior.get('toc_title') and prior['page']==node['page'] and prior.get('heading_level')==node.get('heading_level'):
                a=' '.join(rows[i]['source'] for i in prior['ids']);b=' '.join(rows[i]['source'] for i in node['ids'])
                if a.isupper() and b.isupper() and len(a)+len(b)<180:
                    prior['ids']+=node['ids'];continue
        joined.append(node)
    if source.is_file():
        from .pdf_formulas import preserve_formulas
        with fitz.open(source) as pdf:
            joined=preserve_formulas(joined,rows,pdf)
            joined=_pair_side_images_and_indents(joined,rows,store,pdf,style,notes_pages)
    for n in joined:
        n.pop('_bbox',None)
        n.pop('_avg_sz',None)
    doc['nodes']=joined
    return doc


def _node_image_rect(node,store,pdf):
    if node.get('bbox'):return fitz.Rect(node['bbox'])
    if node.get('source_clip'):return fitz.Rect(node['source_clip'])
    if node.get('asset') and 1<=node.get('page',0)<=len(pdf):
        asset_path=Path(store.job)/node['asset']
        if asset_path.is_file():
            pix=fitz.Pixmap(str(asset_path))
            dpi=node.get('dpi',150) or 150
            w_pt,h_pt=pix.width*72.0/dpi,pix.height*72.0/dpi
            for info in pdf[node['page']-1].get_image_info():
                ir=fitz.Rect(info['bbox'])
                if abs(ir.width-w_pt)<15 and abs(ir.height-h_pt)<15:return ir
    return None


def _pair_side_images_and_indents(nodes,rows,store,pdf,style=None,notes_pages=()):
    """Align small side-by-side icons to the left of their text block, mark bottom-of-page footnotes, and preserve prose indents."""
    margin_counts=Counter();body_top={}
    for n in nodes:
        if n['kind']=='text' and n.get('_bbox') and n.get('ids'):
            meta=rows[n['ids'][0]].get('meta',{})
            if not meta.get('callout') and not meta.get('list_item'):
                margin_counts[round(n['_bbox'][0],0)]+=1
            if style and n.get('_avg_sz',style.body)>style.body*0.88:
                pn=n.get('page',0)
                if pn not in body_top or n['_bbox'][1]<body_top[pn]:
                    body_top[pn]=n['_bbox'][1]
    body_x0=margin_counts.most_common(1)[0][0] if margin_counts else None
    notes_start=min(notes_pages) if notes_pages else None
    out=list(nodes);paired_text=set();i=0
    while i<len(out)-1:
        a,b=out[i],out[i+1]
        if a.get('page')==b.get('page'):
            pair=None
            if a['kind']=='image' and a.get('role')=='figure' and b['kind']=='text' and b.get('_bbox'):
                pair=(i,i+1,a,b)
            elif b['kind']=='image' and b.get('role')=='figure' and a['kind']=='text' and a.get('_bbox'):
                pair=(i+1,i,b,a)
            if pair:
                img_idx,txt_idx,img_node,txt_node=pair
                img_rect=_node_image_rect(img_node,store,pdf)
                tb=fitz.Rect(txt_node['_bbox'])
                if img_rect and img_rect.width<=110 and img_rect.height<=110:
                    vert_ok=abs(img_rect.y0-tb.y0)<=18 or min(img_rect.y1,tb.y1)>=max(img_rect.y0,tb.y0)-4
                    horiz_ok=img_rect.x1<=tb.x0+8 and tb.x0-img_rect.x1<=45
                    if vert_ok and horiz_ok:
                        img_node['side_with_next']=True
                        paired_text.add(id(txt_node))
                        if img_idx>txt_idx:
                            out[txt_idx],out[img_idx]=img_node,txt_node
                        i+=2;continue
        i+=1
    for n in out:
        if n['kind']!='text' or id(n) in paired_text or not n.get('_bbox') or not n.get('ids'):continue
        pn=n.get('page',0);meta=rows[n['ids'][0]].get('meta',{})
        src=' '.join(rows[bid]['source'] for bid in n['ids']).strip()
        if style and 1<=pn<=len(pdf) and (notes_start is None or pn<notes_start):
            page_h=pdf[pn-1].rect.height
            avg_sz=n.get('_avg_sz',style.body)
            top_prose=body_top.get(pn)
            is_fn=(n['_bbox'][1]>page_h*0.50 and avg_sz<=style.body*0.85 and not meta.get('callout')
                   and top_prose is not None and top_prose<n['_bbox'][1]-20
                   and bool(re.match(r'^\s*(?:\[\d{1,3}\]|\d{1,3}(?:[.)]|\s))',src)))
            if is_fn:
                n['footnote']=True
                continue
        if body_x0 is not None:
            is_mono=n.get('mono_override',meta.get('mono'))
            if not meta.get('callout') and not meta.get('list_item') and not is_mono and n['_bbox'][0]>=body_x0+12:
                n['indented']=True
    return out
