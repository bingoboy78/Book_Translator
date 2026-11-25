"""Conservative PDF paragraph joins; raw lines and every layout edit stay auditable."""
from copy import deepcopy
import re

BULLET=re.compile(r'^\s*(?:[-¡•●▪◦–—]|(?:\d+|[A-Za-z]|[ivxlcdmIVXLCDM]+)[.)]\s+|\d+\t\s*|\([A-Za-z0-9]+\)\s+)')
MONO=re.compile(r'courier|mono|consolas|code',re.I)


def starts_item(text):return bool(BULLET.match(text))


def line_break(previous,current):
    a,b=previous['bbox'],current['bbox'];height=max(1,a[3]-a[1],b[3]-b[1])
    return (starts_item(current['text']) or b[1]-a[3]>height*.6 or abs(b[0]-a[0])>22
            or b[0]-a[0]>6 and not starts_item(previous['text'])
            or previous.get('font')!=current.get('font'))


def can_join(left,right):
    if left['kind']!='text' or right['kind']!='text':return False
    a,b=left['lines'][-1],right['lines'][0]
    if starts_item(b['text']) or any(MONO.search(line.get('font','')) for line in (a,b)):return False
    if any('http://' in p['text'].lower() or 'https://' in p['text'].lower() for p in (left,right)):return False
    box,nextbox=a['bbox'],b['bbox'];height=max(1,box[3]-box[1],nextbox[3]-nextbox[1])
    before,after=a['text'].rstrip(),b['text'].lstrip()
    if not before or not after or box[2]-box[0]<80:return False
    soft_wrap=before.endswith('\u00ad') and after[0].islower()
    if (a.get('font')!=b.get('font') and not soft_wrap) or abs(a.get('size',10)-b.get('size',10))>.4:return False
    if not -.1*height<=nextbox[1]-box[3]<=.48*height:return False
    anchor=left['lines'][0]['bbox'][0]
    if not (abs(nextbox[0]-anchor)<=3 or (starts_item(left['text']) or soft_wrap) and 0<=nextbox[0]-anchor<=22):return False
    # Across native blocks require clear continuation; never guess new sentences.
    return not re.search(r'[.!?;:]\s*$',before) and (after[0].islower() or before.endswith(('\u00ad','-')))


def reconstruct(items):
    result=[]
    for item in items:
        current=deepcopy(item)
        if result and can_join(result[-1],current):
            previous=result[-1];previous['text']+='\n'+current['text'];previous['lines'].extend(current['lines'])
            a,b=previous['bbox'],current['bbox'];previous['bbox']=[min(a[0],b[0]),min(a[1],b[1]),max(a[2],b[2]),max(a[3],b[3])]
        else:result.append(current)
    return result


def apply_edits(raw,edits):
    result=raw;previous=len(raw)
    for edit in reversed(edits):
        a,b=edit['start'],edit['end']
        if not 0<=a<=b<=previous:raise ValueError('Overlapping or invalid PDF normalization edits')
        result=result[:a]+edit['replacement']+result[b:];previous=a
    return result


def normalize(raw,literal=False):
    # URL spelling/layout is immutable. Original link targets handle wrapped URLs later.
    if literal or re.search(r'https?://',raw,re.I):return raw,[]
    pattern=r'(?<=[A-Za-z])\u00ad[ \t]*\n[ \t]*(?=[a-z])|(?<=[A-Za-z]-)[ \t]*\n[ \t]*(?=[a-z])|[ \t]*\n[ \t]*|\A\s+|\s+\Z'
    edits=[]
    for match in re.finditer(pattern,raw):
        value=match.group();a,b=match.span()
        soft='\u00ad' in value
        hard=a>0 and raw[a-1]=='-' and b<len(raw) and raw[b].islower()
        replacement='' if soft or hard or a==0 or b==len(raw) else ' '
        edits.append({'start':a,'end':b,'replacement':replacement,'reason':'soft_hyphen_wrap' if soft else 'layout_whitespace'})
    return apply_edits(raw,edits),edits


def restore_raw(normalized,raw,edits):
    if any(any(c!='\u00ad' and not c.isspace() for c in raw[e['start']:e['end']]) or e['replacement'] not in ('',' ') for e in edits):
        raise ValueError('Non-layout content altered by PDF normalization')
    if apply_edits(raw,edits)!=normalized:raise ValueError('PDF normalization audit mismatch')
    return raw
