from collections import Counter
from decimal import Decimal,InvalidOperation
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
from .urls import URL_RE,PROTECTED_LINK_RE,without_urls


def load_glossary(path):
    data=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if isinstance(data,dict) and 'entries' in data:
        data=data['entries']
    elif isinstance(data,dict):
        data=[{'source':k,'target':v} for k,v in data.items()]
    if not isinstance(data,list): raise ValueError('Glossary must be a dictionary or entries list')
    for e in data:
        if not isinstance(e,dict) or not isinstance(e.get('source'),str) or not e['source'].strip() or not isinstance(e.get('target'),str) or not e['target'].strip():
            raise ValueError('Every glossary entry needs nonempty source and target strings')
        for key in ('context','definition'):
            if key in e and not isinstance(e[key],str): raise ValueError(f'Invalid glossary {key}')
        if not isinstance(e.get('variants',[]),list) or not all(isinstance(v,str) and v for v in e.get('variants',[])):
            raise ValueError('Glossary variants must be nonempty strings')
    return data


def relevant_terms(text, context, entries):
    text=without_urls(text)
    candidates=[]
    for e in entries:
        matches=list(re.finditer(r'(?<!\w)'+re.escape(e['source'])+r'(?!\w)',text,re.I))
        if not matches:continue
        cues=e.get('context','').strip()
        if cues and not any(cue.strip().casefold() in (text+' '+context).casefold() for cue in cues.split('|')): continue
        candidates.append((e,matches))
    # A longer expression owns its span (validation set vs validation).
    # A separate short occurrence still selects its own entry/context.
    found=[];covered=[]
    for entry,matches in sorted(candidates,key=lambda item:len(item[0]['source']),reverse=True):
        free=[m for m in matches if not any(a<=m.start() and m.end()<=b for a,b in covered)]
        if free:
            found.append(entry);covered.extend(m.span() for m in free)
    return found


# Include a sign before OR after a currency symbol, e.g. -$25 or $-25.
# A digit immediately before '-' keeps 10-20 a positive range, not a loss.
NUMBER_PATTERN=(r'(?<!\w)(?:(?:[+\-−][ \u00a0\u202f]*(?:[$€£¥₪][ \u00a0\u202f]*)?)|'
                r'(?:[$€£¥₪][ \u00a0\u202f]*[+\-−]?[ \u00a0\u202f]*))?'
                r'\d+(?:(?:[.,]\d+)|(?:[ \u00a0\u202f]\d{3}(?!\d)))*(?:[ \u00a0\u202f]*[%‰])?')


def number_tokens(text):
    return re.findall(NUMBER_PATTERN,text)


def numbers(text,language='en'):
    # A suffix percent/per-mille applies to BOTH explicitly ranged endpoints.
    numeral=r'[+\-−]?\d+(?:(?:[.,]\d+)|(?:[ \u00a0\u202f]\d{3}(?!\d)))*'
    pattern=r'(?<![\w.,])('+numeral+r')(?:[ \t]*([%‰]))?(\s*)(to\b|до\b|[–—-])(\s*)('+numeral+r')\s*([%‰])'
    def range_units(match):
        a,unit,before,separator,after,b,endunit=match.groups()
        # "10% -20%" can express a negative number, not a range separator.
        if separator=='-' and (unit or before or after):return match.group()
        return a+(unit or endunit)+' to '+b+endunit
    text=re.sub(pattern,range_units,text,flags=re.I)
    result=Counter()
    for token in number_tokens(text):
        compact=re.sub(r'[ \u00a0\u202f$€£¥₪]','',token).replace('−','-')
        unit=compact[-1] if compact.endswith(('%','‰')) else ''
        number=compact[:-1] if unit else compact
        if language=='en' and re.fullmatch(r'[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?',number):number=number.replace(',','')
        elif language=='ru' and re.fullmatch(r'[+-]?\d{1,3}(?:,\d{3}){2,}',number):number=number.replace(',','')
        else:number=number.replace(',','.')
        try:value=Decimal(number)
        except InvalidOperation:value=number
        result[(value,unit)]+=1
    return result


SOFT_PREFIXES=('glossary:',)
SOFT_FLAGS=frozenset({'too_long','glossary_retry_review','glossary_omitted_on_plain_recovery'})
CRITICAL_FLAGS=frozenset({
    'empty','numbers_changed','links_changed','reference_markers_changed',
    'editor_comment','no_russian','mostly_english','repeated_sentence',
    'repeated_fragment','too_short','untranslated_source',
})


def is_critical_flag(flag):
    if flag in SOFT_FLAGS or any(flag.startswith(p) for p in SOFT_PREFIXES):
        return False
    return True


def split_flags(flags):
    critical=[f for f in flags if is_critical_flag(f)]
    soft=[f for f in flags if not is_critical_flag(f)]
    return critical,soft


def repeated_fragments(parts,texts):
    """Soft warning for near-duplicated output allocated to distinct source slots."""
    tokens=lambda s:re.findall(r'\w+',s.casefold())
    for i,left in enumerate(parts):
        for right in parts[i+1:]:
            a,b=texts[left['id']],texts[right['id']]
            ta,tb=tokens(a),tokens(b)
            if min(len(a),len(b))<50 or min(len(ta),len(tb))<8:continue
            shared=SequenceMatcher(None,ta,tb,autojunk=False).find_longest_match().size
            if shared<8 or shared<min(len(ta),len(tb))*.8:continue
            sa,sb=tokens(left['source']),tokens(right['source'])
            source_shared=SequenceMatcher(None,sa,sb,autojunk=False).find_longest_match().size
            if source_shared<max(1,min(len(sa),len(sb)))*.6:return True
    return False


_ROMAN_NUMERALS={1:'I',2:'II',3:'III',4:'IV',5:'V',6:'VI',7:'VII',8:'VIII',9:'IX',10:'X',
                 11:'XI',12:'XII',13:'XIII',14:'XIV',15:'XV',16:'XVI',17:'XVII',18:'XVIII',19:'XIX',20:'XX',
                 21:'XXI',22:'XXII',23:'XXIII',24:'XXIV',25:'XXV',26:'XXVI',27:'XXVII',28:'XXVIII',29:'XXIX',30:'XXX'}
_RU_SMALL_WORDS={1:{'один','одна','одно','одного','одной','одну','одним','одном','первый','первая','первое','первого','первой','первую','первом','первых'},
                 2:{'два','две','двое','двух','двумя','второй','вторая','второе','второго','второй','вторую','втором','вторых'},
                 3:{'три','трое','трёх','трех','тремя','третий','третья','третье','третьего','третьей','третью','третьем','третьих'},
                 4:{'четыре','четверо','четырёх','четырех','четырьмя','четвёртый','четвертый','четвертая','четвёртой','четвертой','четвёртую','четвертую'},
                 5:{'пять','пятеро','пяти','пятью','пятый','пятая','пятое','пятой','пятую','пятом','пятых'},
                 6:{'шесть','шести','шестой','шестая','шестое','шестую','шестом','шестых'},
                 7:{'семь','семи','седьмой','седьмая','седьмое','седьмую','седьмом','седьмых'},
                 8:{'восемь','восьми','восьмой','восьмая','восьмое','восьмую','восьмом','восьмых'},
                 9:{'девять','девяти','девятый','девятая','девятое','девятую','девятом','девятых'},
                 10:{'десять','десяти','десятый','десятая','десятое','десятую','десятом','десятых'}}


_EN_UNITS={'zero':0,'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,
           'ten':10,'eleven':11,'twelve':12,'thirteen':13,'fourteen':14,'fifteen':15,'sixteen':16,
           'seventeen':17,'eighteen':18,'nineteen':19,'twenty':20,'thirty':30,'forty':40,'fifty':50,
           'sixty':60,'seventy':70,'eighty':80,'ninety':90}
_EN_WORD_TOKEN=r'(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand)'
_EN_WORD_NUM_RE=re.compile(rf'\b{_EN_WORD_TOKEN}(?:(?:[\s-]+|\s+(?<=hundred\s)and\s+|\s+(?<=thousand\s)and\s+){_EN_WORD_TOKEN})*\b',re.I)


def _en_word_numbers(text):
    values=set()
    lowered=text.casefold()
    for match in _EN_WORD_NUM_RE.finditer(lowered):
        words=[w for w in re.split(r'[\s-]+',match.group().strip()) if w and w!='and']
        if not words:continue
        total=0;current=0;century_prefix=None
        for idx,w in enumerate(words):
            if w in _EN_UNITS:
                val=_EN_UNITS[w]
                if idx==0 and 11<=val<=20 and len(words)>=2 and words[1] not in ('hundred','thousand'):
                    century_prefix=val
                current+=val
            elif w=='hundred':
                current=max(1,current)*100
            elif w=='thousand':
                total+=max(1,current)*1000;current=0
        values.add(Decimal(total+current))
        if century_prefix is not None and len(words) in (2,3):
            tail=sum(_EN_UNITS.get(w,0) for w in words[1:])
            if 0<=tail<100:values.add(Decimal(century_prefix*100+tail))
    for match in re.finditer(r'\b(eighteen|nineteen)\s+([a-z-]+)\s+(?:to|and)\s+([a-z-]+)\b',lowered):
        century=_EN_UNITS[match.group(1)]
        tail=sum(_EN_UNITS.get(w,0) for w in match.group(3).split('-'))
        if 0<tail<100:values.add(Decimal(century*100+tail))
    return values


def _numbers_match(source, translation):
    clean_src=without_urls(source);clean_tr=without_urls(translation)
    if Counter(number_tokens(clean_src))==Counter(number_tokens(clean_tr)):return True
    en=numbers(clean_src,'en');ru=numbers(clean_tr,'ru')
    if en==ru:return True
    missing=en-ru;extra=ru-en
    # Allow AM/PM -> 24h conversion (e.g. "2 p.m." -> "14:00", "4:00 p.m." -> "16:00").
    for m in re.finditer(r'\b(1[0-1]|[1-9])(?::([0-5]\d))?\s*p\.?\s*m\.?(?!\w)',clean_src,re.I):
        h=int(m.group(1));h24=h+12;mm=m.group(2)
        k_src=(Decimal(h),'');k_tr=(Decimal(h24),'')
        if missing.get(k_src,0)>0 and extra.get(k_tr,0)>0:
            missing[k_src]-=1;extra[k_tr]-=1
            if missing[k_src]<=0:del missing[k_src]
            if extra[k_tr]<=0:del extra[k_tr]
            if mm is None and extra.get((Decimal(0),''),0)>0 and re.search(rf'\b{h24}:00\b',clean_tr):
                extra[(Decimal(0),'')]-=1
                if extra[(Decimal(0),'')]<=0:del extra[(Decimal(0),'')]
    # Allow short years ('45 -> 1945) and scaled suffixes ($50K -> 50 000, $5M -> 5 000 000).
    for m in re.finditer(r"(?<!\w)[’'](\d{2})\b",clean_src):
        yy=int(m.group(1))
        for yyyy in (1900+yy,2000+yy):
            k_src=(Decimal(yy),'');k_tr=(Decimal(yyyy),'')
            if missing.get(k_src,0)>0 and extra.get(k_tr,0)>0:
                missing[k_src]-=1;extra[k_tr]-=1
                if missing[k_src]<=0:del missing[k_src]
                if extra[k_tr]<=0:del extra[k_tr]
                break
    for m in re.finditer(r'(?<!\w)[$€£¥₪]?\s*(\d+(?:\.\d+)?)\s*([KkMm])\b',clean_src):
        base=Decimal(m.group(1));mul=1000 if m.group(2).lower()=='k' else 1000000
        k_src=(base,'');k_tr=(base*mul,'')
        if missing.get(k_src,0)>0 and extra.get(k_tr,0)>0:
            missing[k_src]-=1;extra[k_tr]-=1
            if missing[k_src]<=0:del missing[k_src]
            if extra[k_tr]<=0:del extra[k_tr]
    # Allow embedded source integers from alphanumeric tokens like p50, v2, Chapter_1 and spelled-out English numbers.
    word_nums=_en_word_numbers(clean_src) if extra else set()
    for key in list(extra):
        val,unit=key
        if not unit and isinstance(val,Decimal) and val==int(val):
            n_str=str(int(val))
            if val in word_nums or re.search(r'(?:[A-Za-z_]'+re.escape(n_str)+r'|'+re.escape(n_str)+r'(?:st|nd|rd|th|[A-Za-z_]))',clean_src,re.I):
                extra[key]-=1
                if extra[key]<=0:del extra[key]
    if not extra:
        # Check ordinals like "14th" -> "XIV" and small standalone integers 1..10 -> Russian word
        ru_words=set(re.findall(r'[а-яё]+',clean_tr.casefold()))
        for n in [int(m.group(1)) for m in re.finditer(r'\b(\d+)(?:st|nd|rd|th)\b',clean_src,re.I)]:
            key=(Decimal(n),'')
            if missing.get(key,0)>0 and n in _ROMAN_NUMERALS and re.search(r'(?<!\w)'+_ROMAN_NUMERALS[n]+r'(?!\w)',clean_tr):
                missing[key]-=1
                if missing[key]<=0:del missing[key]
        for key in list(missing):
            val,unit=key
            if not unit and isinstance(val,Decimal) and val==int(val) and 1<=int(val)<=10:
                if ru_words&_RU_SMALL_WORDS[int(val)]:
                    missing[key]-=1
                    if missing[key]<=0:del missing[key]
        return not missing
    for m in re.finditer(r'\b(\d+)(?:st|nd|rd|th)\b',clean_src,re.I):
        val=Decimal(m.group(1));key=(val,'');pct=(val,'%')
        if missing.get(key,0)>0 and extra.get(pct,0)>0:
            missing[key]-=1;extra[pct]-=1
            if missing[key]<=0:del missing[key]
            if extra[pct]<=0:del extra[pct]
    return not missing and not extra


_INLINE_LINK_TOKEN_RE=re.compile(r'\[\[/?l\d+\]\]')


def assess(source, translation, terms=()):
    source=_INLINE_LINK_TOKEN_RE.sub('',source or '')
    translation=_INLINE_LINK_TOKEN_RE.sub('',translation or '')
    flags=[]
    instruction_phrases=('keep the original voice','input strings are book data',
                         'no alternatives, introductions','explanations to text fields',
                         'return only json matching','protected_parts_restored_by_program')
    if any(p in translation.casefold() and p not in source.casefold() for p in instruction_phrases):
        flags.append('editor_comment')
    if re.search(r'(?i)пожалуйста,?\s*переведите\s+следующ|please translate the following|produce only the .*translation',translation):
        flags.append('editor_comment')
    if (re.search(r'(?i)(?:пожалуйста[, ]*)?(?:предоставьте|пришлите|отправьте)\s+(?:исходный\s+)?текст.{0,70}перев',translation)
            and not re.search(r'(?i)(?:provide|send|supply).{0,35}text.{0,35}translat',source)):
        flags.append('editor_comment')
    if not translation.strip(): return ['empty']
    # Exact copied tokens are safe even when a comma could be a decimal or
    # thousands separator; otherwise compare English and Russian conventions.
    if not _numbers_match(source,translation):
        flags.append('numbers_changed')
    if len(translation)<len(source)*0.55: flags.append('too_short')
    if len(translation)>max(200,len(source)*3): flags.append('too_long')
    has_editor_colon=re.search(r"okay,?\s+here|here(?:'s| is) (?:a|the)|key improvements|вот (?:перевод|исправлен)|previous_context|text_to_translate|glossary_reference",translation,re.I)
    has_tr_colon=re.search(r"перевод(?:\s+текста)?\s*:",translation,re.I) and not re.search(r"\btranslated\s+by\b",source,re.I)
    if has_editor_colon or has_tr_colon:
        flags.append('editor_comment')
    prose=without_urls(translation);source_prose=without_urls(source)
    ru=len(re.findall('[А-Яа-яЁё]',prose))
    en=len(re.findall('[A-Za-z]',prose))
    if en>=20 and en>ru: flags.append('mostly_english')
    is_alnum_id=bool(re.fullmatch(r'\s*(?=[A-Za-z\d_-]*\d)[A-Za-z\d_-]{2,24}\s*',source_prose)) and source_prose.strip()==prose.strip()
    if re.search('[A-Za-z]{3}',source_prose) and not ru and not re.fullmatch(r'\s*[A-Z\d\W]+\s*',source_prose) and not is_alnum_id:
        flags.append('no_russian')
    if Counter(PROTECTED_LINK_RE.findall(source))!=Counter(PROTECTED_LINK_RE.findall(translation)):flags.append('links_changed')
    if Counter(re.findall(r'\[\d+\]',source)) != Counter(re.findall(r'\[\d+\]',translation)):
        flags.append('reference_markers_changed')
    sentences=[s.strip().rstrip('.!?…').casefold() for s in re.split(r'[.!?]+\s+',translation) if len(s.strip().rstrip('.!?…'))>40]
    if any(n>1 for n in Counter(sentences).values()): flags.append('repeated_sentence')
    for e in terms:
        if not any(term_present(v,translation) for v in [e['target']]+e.get('variants',[])):
            flags.append('glossary:'+e['source'])
    return sorted(set(flags))


# Explicit term families: avoid indiscriminate stemming, which conflates meanings.
_FAMILIES=[
    'модель модели моделью моделями моделей моделям моделях',
    'языковой языковая языковое языковые языкового языковому языковую языковым языковом языковых языковыми',
    'обучающий обучающая обучающее обучающие обучающего обучающему обучающую обучающим обучающем обучающей обучающих обучающими',
    'данные данных данным данными',
    'признак признака признаку признаком признаке признаки признаков признакам признаками признаках',
    'классификация классификации классификацию классификацией классификаций классификациям классификациями классификациях',
    'управление управления управлению управлением управлении',
    'продукт продукта продукту продуктом продукте продукты продуктов продуктам продуктами продуктах',
    'менеджер менеджера менеджеру менеджером менеджере менеджеры менеджеров менеджерам менеджерами менеджерах',
    'исследование исследования исследованию исследованием исследовании исследований исследованиям исследованиями исследованиях',
    'требование требования требованию требованием требовании требований требованиям требованиями требованиях',
    'пользователь пользователя пользователю пользователем пользователе пользователи пользователей пользователям пользователями пользователях',
    'стратегия стратегии стратегию стратегией стратегий стратегиям стратегиями стратегиях',
    'потребность потребности потребностью потребностей потребностям потребностями потребностях',
]
from .term_forms import FAMILIES as _EXTRA_FAMILIES
_FAMILIES+=_EXTRA_FAMILIES
# Family identities must never equal a literal token, especially a number.
_FORM={word.replace('ё','е'):('ru-form',i) for i,family in enumerate(_FAMILIES) for word in family.split()}


# Conservative Russian inflectional case-ending normalization for words absent from _FORM.
_RU_CASE_ENDINGS=(
    'ями','ами','ого','его','ому','ему','ыми','ими','иям','иях','ием','ией',
    'ой','ей','ою','ею','ую','юю','ым','им','ом','ем','ых','их','ах','ях',
    'ам','ям','ов','ев','ий','ия','ие','ию','ья','ье','ью','ы','и','а','я','у','ю','е','о','ь'
)


def _normalize_term_token(word):
    if word in _FORM:
        return _FORM[word]
    if re.fullmatch(r'[а-я]{5,}',word):
        for ending in _RU_CASE_ENDINGS:
            if word.endswith(ending) and len(word)-len(ending)>=4:
                return ('ru-stem',word[:-len(ending)])
        return ('ru-stem',word)
    return word


def term_present(term,text):
    tokens=lambda value:re.findall(r'[\w]+|[^\w\s]',value.casefold().replace('ё','е'))
    needle=[_normalize_term_token(w) for w in tokens(term)]
    haystack=[_normalize_term_token(w) for w in tokens(text)]
    return bool(needle) and any(haystack[i:i+len(needle)]==needle for i in range(len(haystack)-len(needle)+1))
