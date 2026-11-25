"""Bounded native retranslation; numbers and references must survive, never guessed."""
import re
import uuid
from .quality import assess,NUMBER_PATTERN,CRITICAL_FLAGS


PROTECTED=re.compile(r'https?://[^\s<>]+|\[\d+\]|'+NUMBER_PATTERN,re.I)
HARD={'empty','numbers_changed','links_changed','reference_markers_changed','editor_comment'}
CRITICAL=CRITICAL_FLAGS


def protect(source):
    prefix='ZXQ'+uuid.uuid4().hex[:8].upper()+'X'
    while prefix in source:prefix='ZXQ'+uuid.uuid4().hex[:8].upper()+'X'
    values={}
    def substitute(match):
        token=prefix+str(len(values))+'QXZ'
        values[token]=match.group()
        return token
    return PROTECTED.sub(substitute,source),values


def restore(text,values):
    if any(text.count(token)!=1 for token in values):
        raise ValueError('Missing or repeated protected value')
    for token,value in values.items():text=text.replace(token,value)
    if re.search(r'ZXQ[A-F0-9]{8}X\d+QXZ',text):raise ValueError('Unknown protected value')
    return text


def chunks(source,limit):
    """Lossless word boundaries; placeholder tokens are never split."""
    result=[];current=''
    for word in re.findall(r'\S+\s*|\s+',source):
        if current and len(current)+len(word)>limit:
            result.append(current);current=''
        current+=word
    if current:result.append(current)
    return result


def repair_native(model,unit,terms,problems,attempt):
    # Imports here avoid a circular dependency with UnitModel's public adapter.
    from .units import model_parts,validate_result,InvalidCandidate
    model.last_details={'repair_attempt':attempt,'problems':problems,'native_fragments':[]}
    answers=[];issues=[]
    for part in model_parts(unit):
        source=part['source'];url_shield=model.url_protection(part,unit)
        masked,values=protect(url_shield.masked);translated=[]
        for fragment in chunks(masked,240 if attempt==1 else 120):
            if not fragment.strip():translated.append(fragment);continue
            text,details=model.ollama.translate(fragment,'',terms[:12],max_output=model.output_budget([{'source':fragment}]))
            model.last_details['native_fragments'].append({'id':part['id'],'source':fragment,'details':details})
            leading=fragment[:len(fragment)-len(fragment.lstrip())]
            trailing=fragment[len(fragment.rstrip()):]
            translated.append(leading+text.strip()+trailing)
            if details.get('context_and_glossary_omitted_on_retry'):issues.append('glossary_omitted_on_plain_recovery')
        try:
            text=url_shield.restore(restore(''.join(translated),values))
            if set(assess(source,text))&HARD:raise ValueError('Repair still changes protected content or contains instructions')
        except ValueError as error:
            raise InvalidCandidate('Invalid protected repair: '+str(error),model.last_details) from error
        answers.append({'id':part['id'],'text':text})
    return validate_result(unit,{'parts':answers,'issues':sorted(set(issues))})
