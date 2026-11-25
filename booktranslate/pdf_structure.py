"""Source-backed PDF presentation, independent of saved translation checkpoints."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import re
import pymupdf as fitz

LAYOUT_KEYWORD='booktranslate-reader-v2'


def key(text):return ''.join(c.casefold() for c in text if c.isalnum())


def navigation_title(text):
    text=' '.join(text.split())
    return text if len(text)<=180 else text[:177].rsplit(' ',1)[0]+'…'


def figure_regions(page):
    """Separate graphics, excluding full-page scans and plain table/rule lines."""
    words=page.get_text('words')
    def region_ok(box):
        if box.width<=5 or box.height<=5 or box.get_area()>=page.rect.get_area()*.85:return False
        contained=[w for w in words if fitz.Rect(w[:4]).get_area() and (fitz.Rect(w[:4])&box).get_area()/fitz.Rect(w[:4]).get_area()>.7]
        # Page/paragraph facsimiles are not individual illustrations.
        if len(contained)>60:return False
        if box.get_area()>page.rect.get_area()*.45 and box.height>page.rect.height*.5:return False
        return True
    boxes=[(fitz.Rect(i['bbox']),True) for i in page.get_image_info()]
    for drawing in page.get_drawings():
        colored=drawing.get('fill') is not None and any(c<.9 for c in drawing['fill'])
        curved=any(item[0]=='c' or (item[0]=='l' and abs(item[1].x-item[2].x)>3 and abs(item[1].y-item[2].y)>3) for item in drawing['items'])
        rectangle=any(item[0]=='re' and item[1].width>10 and item[1].height>10 for item in drawing['items'])
        box=fitz.Rect(drawing['rect'])
        if box.get_area()>=page.rect.get_area()*.85:continue
        boxes.append((box+(-1,-1,1,1),colored or curved or rectangle))
    boxes=[(b&page.rect,eligible) for b,eligible in boxes if b.get_area()<page.rect.get_area()*.85]
    merged=[]
    for box,eligible in boxes:
        changed=True
        while changed:
            changed=False
            for i,(other,other_eligible) in enumerate(merged):
                if (box+(-5,-5,5,5)).intersects(other):
                    merged.pop(i);box|=other;eligible=eligible or other_eligible;changed=True;break
        merged.append((box,eligible))
    return [b for b,eligible in merged if eligible and region_ok(b)]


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
        with fitz.open(source) as pdf:joined=preserve_formulas(joined,rows,pdf)
    doc['nodes']=joined
    return doc
