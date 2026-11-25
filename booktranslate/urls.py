"""Literal HTTP(S) text: mask before inference and restore only from the source."""
from bisect import bisect_right
from collections import defaultdict,Counter
import re,uuid

URL_RE=re.compile(r'https?://[^\s<>"“”«»]+',re.I)
URL_TOKEN_RE=re.compile(r'ZXU[A-F0-9]{8}X\d+UXZ')


def without_urls(text):return URL_RE.sub(' ',text)


def compact_url(text):return ''.join(c for c in text if not c.isspace() and c!='\u00ad')


class URLProtection:
    def __init__(self,source,ranges=()):
        self.source=source
        spans=sorted([m.span() for m in URL_RE.finditer(source)]+list(ranges))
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
            if URL_RE.match(value) and re.search(r'\s',value) and value in text:
                text=text.replace(value,token,1);used.add(token)
        available=defaultdict(list)
        for token,value in self.values.items():
            if token not in used:available[compact_url(value)].append(token)
        def replace(match):
            tokens=available.get(compact_url(match.group()),[])
            return tokens.pop(0) if tokens else ''
        text=URL_RE.sub(replace,text)
        for token,value in self.values.items():
            if not URL_RE.match(value):text=text.replace(value,token,1)
        return text

    def restore(self,text):
        if not isinstance(text,str):raise ValueError('Protected URL output must be text')
        if any(text.count(token)!=1 for token in self.values):raise ValueError('Missing or repeated protected URL')
        for token in URL_TOKEN_RE.findall(text):
            if token not in self.values and token not in self.source:raise ValueError('Unknown protected URL')
        for token,value in self.values.items():text=text.replace(token,value)
        if Counter(URL_RE.findall(self.source))!=Counter(URL_RE.findall(text)):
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
    text=' '.join(strings);positions=[i for i,c in enumerate(text) if not c.isspace() and c!='\u00ad']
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
