"""Literal HTTP(S) text: mask before inference and restore only from the source."""
from bisect import bisect_right
from collections import defaultdict,Counter
import re,uuid

_ZW=r'[\u200b\u200c\u200d\ufeff\u00ad]*'
URL_RE=re.compile(rf'(?:https?{_ZW}:{_ZW}/{_ZW}/|mailto:{_ZW})[^\s<>"“”«»]*[^\s<>"“”«».,;:!?)]',re.I)
EMAIL_RE=re.compile(rf'\b[A-Za-z0-9._%+\u200b\u00ad-]+@[A-Za-z0-9.\u200b\u00ad-]+\.{_ZW}[A-Za-z]{{2,}}\b')
WWW_RE=re.compile(rf'\bwww\.{_ZW}[A-Za-z0-9.\u200b\u00ad-]+\.{_ZW}[A-Za-z]{{2,}}(?:/[^\s<>"“”«»]*[^\s<>"“”«».,;:!?)])?',re.I)
PROTECTED_LINK_RE=re.compile(f'{URL_RE.pattern}|{EMAIL_RE.pattern}|{WWW_RE.pattern}',re.I)
URL_TOKEN_RE=re.compile(r'ZXU[A-F0-9]{8}X\d+UXZ')


def without_urls(text):return PROTECTED_LINK_RE.sub(' ',text)


def compact_url(text):return ''.join(c for c in text if not c.isspace() and c not in '\u00ad\u200b\u200c\u200d\ufeff')


class URLProtection:
    def __init__(self,source,ranges=()):
        self.source=source
        spans=sorted([m.span() for m in PROTECTED_LINK_RE.finditer(source)]+list(ranges))
        merged=[]
        for a,b in spans:
            if not 0<=a<b<=len(source):raise ValueError('Invalid source URL range')
            if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
            else:merged.append((a,b))
        prefix='ZXU'+uuid.uuid4().hex[:8].upper()+'X'
        while prefix in source:prefix='ZXU'+uuid.uuid4().hex[:8].upper()+'X'
        self.ranges=merged;self.values={};pieces=[];cursor=0
        for a,b in merged:
            token=prefix+str(len(self.values))+'UXZ';self.values[token]=source[a:b]
            pieces.extend((source[cursor:a],token));cursor=b
        self.masked=''.join(pieces)+source[cursor:]

    def candidate(self,text):
        """Keep each valid target's identity when Russian clauses are reordered.

        Unknown/altered candidate URLs are removed, leaving a gap for editing
        against source tokens. Never assign several targets by guessed position.
        """
        used=set()
        for token,value in sorted(self.values.items(),key=lambda item:len(item[1]),reverse=True):
            if PROTECTED_LINK_RE.match(value) and re.search(r'\s',value) and value in text:
                text=text.replace(value,token,1);used.add(token)
        available=defaultdict(list)
        for token,value in self.values.items():
            if token not in used:available[compact_url(value)].append(token)
        def replace(match):
            tokens=available.get(compact_url(match.group()),[])
            return tokens.pop(0) if tokens else ''
        text=PROTECTED_LINK_RE.sub(replace,text)
        for token,value in self.values.items():
            if not PROTECTED_LINK_RE.match(value):text=text.replace(value,token,1)
        return text

    def restore(self,text):
        if not isinstance(text,str):raise ValueError('Protected URL output must be text')
        if any(text.count(token)!=1 for token in self.values):raise ValueError('Missing or repeated protected URL')
        for token in URL_TOKEN_RE.findall(text):
            if token not in self.values and token not in self.source:raise ValueError('Unknown protected URL')
        for token,value in self.values.items():text=text.replace(token,value)
        if Counter(PROTECTED_LINK_RE.findall(self.source))!=Counter(PROTECTED_LINK_RE.findall(text)):
            raise ValueError('Added, missing or changed URL')
        return text


def url_ranges_for_store(store):
    """Use original link targets to locate wrapped/split visible URLs exactly.

    Whitespace and PDF soft hyphens may separate the same URL across blocks or
    EPUB inline slots. No URL is guessed from an arbitrary following sentence.
    Source strings and saved block IDs remain unchanged.
    """
    rows=store.rows();doc=store.meta('document');known=set()
    for page in doc.get('pages',[]):
        known.update(link.get('uri','') for link in page.get('links',[]) if link.get('kind')=='uri')
    if doc.get('format')=='epub':
        import zipfile
        from .epub import parse_xml
        with zipfile.ZipFile(store.job/'source.epub') as z:
            for member in doc.get('members',[]):
                for el in parse_xml(z.read(member)).iter():
                    if isinstance(el.tag,str):known.add(el.get('href',''))
    known={compact_url(u) for u in known if re.match(r'https?://',u,re.I)}
    if not known:return {}
    strings=[];starts=[];offset=0
    for row in rows:
        starts.append(offset);strings.append(row['source']);offset+=len(row['source'])+1
    text=' '.join(strings);positions=[i for i,c in enumerate(text) if not c.isspace() and c not in '\u00ad\u200b\u200c\u200d\ufeff']
    compact=''.join(text[i] for i in positions);ranges=defaultdict(list)
    pattern=re.compile('|'.join(re.escape(u) for u in sorted(known,key=len,reverse=True)),re.I)
    for match in pattern.finditer(compact):
        a,b=positions[match.start()],positions[match.end()-1]+1
        index=bisect_right(starts,a)-1
        while index<len(rows) and starts[index]<b:
            left=max(a-starts[index],0);right=min(b-starts[index],len(strings[index]))
            if left<right:ranges[rows[index]['id']].append((left,right))
            index+=1
    return dict(ranges)
