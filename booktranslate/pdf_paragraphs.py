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


def _can_join_same_line(left,right):
    if left.get('kind')!='text' or right.get('kind')!='text':return False
    if not left.get('lines') or len(right.get('lines') or ())!=1:return False
    if bool(left.get('callout'))!=bool(right.get('callout')):return False
    a,b=left['lines'][-1],right['lines'][0]
    if left.get('mono') or MONO.search(a.get('font','')):return False
    right_mono=bool(right.get('mono') or MONO.search(b.get('font','')))
    if right_mono and (starts_item(right['text']) or len(b['text'].strip())>40):return False
    ah=a['bbox'][3]-a['bbox'][1];bh=b['bbox'][3]-b['bbox'][1]
    height=min(ah,bh)
    if height<=0:return False
    overlap=min(a['bbox'][3],b['bbox'][3])-max(a['bbox'][1],b['bbox'][1])
    if overlap<height*(0.5 if right_mono else 0.55):return False
    sz_a,sz_b=a.get('size',10),b.get('size',10)
    if abs(sz_a-sz_b)>(4.5 if right_mono else 0.6):return False
    dx=b['bbox'][0]-a['bbox'][2]
    if not (-2<=dx<=max(20.0,max(sz_a,sz_b)*2.2)):return False
    if len(left['lines'])>1 and b['bbox'][0]>max(l['bbox'][2] for l in left['lines'][:-1])+4:
        return False
    return True


def _merge_line_into(left,right):
    a,b=left['lines'][-1],right['lines'][0]
    def _join(head,tail):
        if not head or not tail:return head+tail
        if head[-1].isspace() or tail[0].isspace() or tail[0] in ',.;:)]?!':return head+tail
        return head+' '+tail
    left['text']=_join(left['text'].rstrip(' '),right['text'].lstrip(' '))
    a['text']=_join(a['text'],b['text'])
    a['bbox']=[min(a['bbox'][0],b['bbox'][0]),min(a['bbox'][1],b['bbox'][1]),
               max(a['bbox'][2],b['bbox'][2]),max(a['bbox'][3],b['bbox'][3])]
    lb,rb=left['bbox'],right['bbox']
    left['bbox']=[min(lb[0],rb[0]),min(lb[1],rb[1]),max(lb[2],rb[2]),max(lb[3],rb[3])]
    if left.get('italic') and not right.get('italic'):left['italic']=False


def reconstruct(items):
    horizontal=[]
    for item in items:
        current=deepcopy(item)
        merged=False
        for prev in reversed(horizontal):
            if _can_join_same_line(prev,current):
                _merge_line_into(prev,current)
                merged=True;break
        if not merged:horizontal.append(current)
    result=[]
    for current in horizontal:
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
