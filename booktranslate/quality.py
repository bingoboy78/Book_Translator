from collections import Counter
from decimal import Decimal,InvalidOperation
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
from .urls import URL_RE,without_urls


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


def assess(source, translation, terms=()):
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
    if Counter(number_tokens(source))!=Counter(number_tokens(translation)) and numbers(source,'en')!=numbers(translation,'ru'):
        flags.append('numbers_changed')
    if len(translation)<len(source)*0.55: flags.append('too_short')
    if len(translation)>max(200,len(source)*3): flags.append('too_long')
    if re.search(r"okay,?\s+here|here(?:'s| is) (?:a|the)|key improvements|перевод(?:\s+текста)?\s*:|вот (?:перевод|исправлен)|previous_context|text_to_translate|glossary_reference",translation,re.I):
        flags.append('editor_comment')
    prose=without_urls(translation);source_prose=without_urls(source)
    ru=len(re.findall('[А-Яа-яЁё]',prose))
    en=len(re.findall('[A-Za-z]',prose))
    if en>=20 and en>ru: flags.append('mostly_english')
    is_alnum_id=bool(re.fullmatch(r'\s*(?=[A-Za-z\d_-]*\d)[A-Za-z\d_-]{2,24}\s*',source_prose)) and source_prose.strip()==prose.strip()
    if re.search('[A-Za-z]{3}',source_prose) and not ru and not re.fullmatch(r'\s*[A-Z\d\W]+\s*',source_prose) and not is_alnum_id:
        flags.append('no_russian')
    if Counter(URL_RE.findall(source))!=Counter(URL_RE.findall(translation)):flags.append('links_changed')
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
