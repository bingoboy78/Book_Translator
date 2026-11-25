"""Strict text checks for this exporter's equal-width, page-split PDF tables."""
import re
import pymupdf


def normalized_text(text):
    # U+00AD is a discretionary layout hint, not a word character. ReportLab
    # omits it when a word is rendered without the original source line break.
    return re.sub(r'\s+','',text.replace('\u00ad',''))


class TableTextCheck:
    def __init__(self,pdf):
        self.pdf=pdf;self.spans=None;self.columns={}

    def column_pages(self,count,column):
        key=(count,column)
        if key in self.columns:return self.columns[key]
        if self.spans is None:
            self.spans=[]
            for page in self.pdf:
                data=page.get_text('dict',flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
                self.spans.append([(s['bbox'],normalized_text(s['text'])) for block in data['blocks']
                    for line in block.get('lines',[]) for s in line['spans']
                    if s['bbox'][3]<=page.rect.height-38])
        pages=[]
        for page,spans in zip(self.pdf,self.spans):
            # build_pdf reserves44pt side margins and uses equal-width columns.
            # Restrict to this physical column; never borrow words from another.
            width=(page.rect.width-88)/count
            left=44+column*width;right=left+width
            pages.append(''.join(text for box,text in spans if box[0]>=left-1 and box[2]<=right+1))
        self.columns[key]=pages
        return pages

    def contains(self,text,count,column,header):
        wanted=normalized_text(text);header=normalized_text(header)
        if not wanted:return True
        pages=self.column_pages(count,column)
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
