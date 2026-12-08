"""Strict text checks for this exporter's equal-width, page-split PDF tables."""
import re
import pymupdf


PUA_SYMBOL_MAP={
    '\uf09a':'•','\uf0a1':'•','\uf0a7':'•','\uf0b7':'•','\uf0d8':'•','\uf0fc':'•',
    '\uf0ac':'←','\uf0ad':'↑','\uf0ae':'→','\uf0af':'↓',
    '\uf0dc':'⇐','\uf0de':'⇒','\uf0df':'⇔',
    '\U0001f4a1':'★','\U0001f4cc':'•','\U0001f4dd':'✎',
    '\u2705':'✓','\u274c':'✗','\U0001f680':'→','\u0964':'.',
}
PUA_SYMBOL_RE=re.compile('['+''.join(PUA_SYMBOL_MAP)+']')


def normalized_text(text):
    # U+00AD is a discretionary layout hint, not a word character. ReportLab
    # omits it when a word is rendered without the original source line break.
    text=PUA_SYMBOL_RE.sub(lambda m:PUA_SYMBOL_MAP[m.group()],text.replace('\u00ad','').replace('\ufeff','').replace('\ufe0f',''))
    return re.sub(r'\s+','',text)


def footnote_cutoff_y(page):
    """Return the y-coordinate of the exporter's footnote divider rule, else page.rect.height - 38."""
    limit=page.rect.height-38
    for d in page.get_drawings():
        r=d['rect'];col=d.get('color') or ()
        if (r.height<1 and 50<=r.width<=130 and abs(r.x0-50)<2 and r.y0>page.rect.height*0.2
                and len(col)==3 and all(abs(a-b)<0.02 for a,b in zip(col,(0.604,0.659,0.702)))):
            limit=min(limit,r.y0)
    return limit


class TableTextCheck:
    def __init__(self,pdf):
        self.pdf=pdf;self.spans=None;self.columns={}

    def column_pages(self,count,column,col_ratios=None,col_span=1):
        ratios=tuple(col_ratios) if col_ratios else None
        key=(count,column,ratios,col_span)
        if key in self.columns:return self.columns[key]
        if self.spans is None:
            self.spans=[]
            for page in self.pdf:
                cutoff=footnote_cutoff_y(page)
                data=page.get_text('dict',flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
                self.spans.append([(s['bbox'],normalized_text(s['text'])) for block in data['blocks']
                    for line in block.get('lines',[]) for s in line['spans']
                    if s['bbox'][3]<=cutoff])
        pages=[]
        if ratios and len(ratios)==count and sum(ratios)>0:
            total=sum(max(0.05,float(r)) for r in ratios)
            norm_ratios=[max(0.05,float(r))/total for r in ratios]
        else:
            norm_ratios=[1.0/count]*count
        for page,spans in zip(self.pdf,self.spans):
            # build_pdf reserves 44pt side margins; restrict to the exact physical column span.
            total_w=page.rect.width-88
            left=44+sum(norm_ratios[:column])*total_w
            right=44+sum(norm_ratios[:column+max(1,col_span)])*total_w
            pages.append(''.join(text for box,text in spans if box[0]>=left-1 and box[2]<=right+1))
        self.columns[key]=pages
        return pages

    def contains(self,text,count,column,header,col_ratios=None,col_span=1):
        wanted=normalized_text(text);header=normalized_text(header)
        if not wanted:return True
        pages=self.column_pages(count,column,col_ratios=col_ratios,col_span=col_span)
        for index,page in enumerate(pages):
            start=0
            # A fragment at the bottom of a page may be shorter than a search
            # prefix. Search every possible start, then require exact content.
            while (pos:=page.find(wanted[0],start))>=0:
                remaining=wanted;current=index;chunk=page[pos:]
                while True:
                    if chunk.startswith(remaining):return True
                    if not remaining.startswith(chunk) or current+1>=len(pages):break
                    remaining=remaining[len(chunk):];current+=1;chunk=pages[current]
                    # Only the known repeatRows=1 header, only at a page start.
                    if header and chunk.startswith(header):chunk=chunk[len(header):]
                    if not chunk:break
                start=pos+1
        return False
