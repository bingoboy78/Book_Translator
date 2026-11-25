"""Explicit, bounded local integration check. Never run from unittest discovery."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pymupdf as fitz
from booktranslate.model import Config
from booktranslate.pipeline import prepare,run_job,status
from booktranslate.export import export_job,write_report
from booktranslate.store import Store

root=Path(__file__).resolve().parents[1]/'validation'/'live-12b'
root.mkdir(parents=True,exist_ok=True)
source=root/'source.pdf';job=root/'job'
if not source.exists():
    d=fitz.open();p=d.new_page()
    p.insert_text((48,60),'Product discovery',fontsize=18)
    p.insert_textbox(fitz.Rect(48,95,540,200),
        'A product manager validates customer needs before committing to a solution. '
        'The team must not treat assumptions as verified requirements. '
        'Revenue increased by 25% in 2025. Acceptance criteria must be measurable.',fontsize=11)
    d.save(source);d.close()
if not job.exists():prepare(source,job,Config(model='translategemma:12b',max_chars=700,timeout=600))
before=status(job)
print('BEFORE',json.dumps(before,ensure_ascii=False),flush=True)
run_job(job,limit=1,progress=lambda *args:print('BLOCK',*args,flush=True))
print('AFTER_FIRST_BATCH',json.dumps(status(job),ensure_ascii=False),flush=True)
run_job(job,limit=2,progress=lambda *args:print('RESUMED',*args,flush=True))
print('FINAL',json.dumps(status(job),ensure_ascii=False),flush=True)
write_report(job)
with Store.open(job) as s:
    for r in s.rows(): print(json.dumps({'id':r['id'],'source':r['source'],'translation':r['translation'],'flags':r['flags']},ensure_ascii=False),flush=True)
dest=root/'translated.pdf'
if not dest.exists():export_job(job,dest,allow_review=True)
print('OUTPUT',dest,flush=True)
