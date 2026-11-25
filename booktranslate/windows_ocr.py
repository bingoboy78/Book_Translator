"""Use the Windows OCR language packs already installed; never install or call cloud APIs."""
import json
import math
import os
from pathlib import Path
import subprocess


def recognize(image,language='eng'):
    if os.name!='nt':raise RuntimeError('Windows OCR requires Windows')
    language={'eng':'en','heb':'he','rus':'ru'}.get(language,language)
    script=Path(__file__).with_suffix('.ps1')
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
                           '-File',str(script),'-InputPath',str(Path(image).resolve()),'-Language',language],
                          capture_output=True,encoding='utf8',errors='replace',timeout=90,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise RuntimeError('Windows OCR failed or required language pack is unavailable')
    try:
        data=json.loads(result.stdout.lstrip('\ufeff'))
        if not isinstance(data,dict) or not all(isinstance(data[k],(int,float)) and data[k]>0 and math.isfinite(data[k]) for k in ('width','height')):
            raise ValueError('Invalid bitmap dimensions')
        if not isinstance(data.get('lines'),list):raise ValueError('Missing OCR lines')
        for line in data['lines']:
            if not isinstance(line.get('text'),str) or len(line['bbox'])!=4 or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in line['bbox']):raise ValueError('Invalid OCR line')
        return data
    except (ValueError,KeyError,TypeError,AttributeError) as error:raise RuntimeError('Invalid Windows OCR response') from error


def text_dictionary(data,page_rect):
    sx=page_rect.width/data['width'];sy=page_rect.height/data['height'];blocks=[]
    for line in data['lines']:
        if not line['text'].strip():continue
        box=[line['bbox'][0]*sx,line['bbox'][1]*sy,line['bbox'][2]*sx,line['bbox'][3]*sy]
        blocks.append({'type':0,'bbox':box,'lines':[{'spans':[{'text':line['text'],'bbox':box,'size':max(1,(box[3]-box[1])*0.75)}]}]})
    return {'blocks':blocks}
