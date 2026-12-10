import json
import os
import http.client
import time
import urllib.error
import urllib.parse
import urllib.request
from .model import Config
from .quality import assess
from .urls import URLProtection,URL_TOKEN_RE,URL_RE


class TranslationError(RuntimeError): pass


class TrialConnectionError(RuntimeError):
    """Infrastructure failure must pause a trial, not consume editorial attempts."""


class GenerationLimitError(TranslationError):
    def __init__(self,message,details):
        super().__init__(message)
        self.details=details


def select_installed_model(models):
    names={m.get('name') or m.get('model') for m in models}
    names={n for n in names if isinstance(n,str) and n.split(':')[0]=='translategemma'}
    if not names:
        raise TranslationError('В Ollama не найдена установленная TranslateGemma. Установите её в Ollama и повторите запуск.')
    for preferred in ('translategemma:12b','translategemma:4b','translategemma:latest'):
        if preferred in names: return preferred
    return sorted(names)[0]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise TranslationError('Ollama redirects are not permitted')


def build_prompt(source, context, terms, config, minimal=False):
    language={'en':'English','he':'Hebrew'}[config.source_lang]
    url_instruction='Copy every ZXU...UXZ token exactly once without any change.\n' if URL_TOKEN_RE.search(source) else ''
    if minimal or (not context.strip() and not terms):
        prompt=(url_instruction+f'You are a professional {language} ({config.source_lang}) to Russian (ru) translator. '
                f'Your goal is to accurately convey the meaning and nuances of the original {language} text '
                'while adhering to Russian grammar, vocabulary, and cultural sensitivities.\n'
                'Produce only the Russian translation, without any additional explanations or commentary. '
                f'Please translate the following {language} text into Russian:\n\n\n'+source)
        if len(prompt.encode('utf8'))>config.num_ctx-config.num_predict-256:
            raise ValueError('Prompt exceeds conservative context budget')
        return prompt
    intro=(url_instruction+f'You are a professional {language} ({config.source_lang}) to Russian (ru) translator. '
           f'Your goal is to accurately convey the meaning and nuances of the original {language} text '
           'while adhering to Russian grammar, vocabulary, and cultural sensitivities.\n'
           'Produce only the Russian translation, without any additional explanations or commentary. '
           'Translate every sentence without omissions or summaries. Preserve all numbers, URLs, '
           'reference markers, negations, and paragraph boundaries.\n')
    if terms:
        intro+='Terminology reference (do not translate this reference):\n'
        intro+='\n'.join(f"{e['source']} = {e['target']} ({e.get('definition','')})" for e in terms)+'\n'
    suffix=f'Please translate the following {language} text into Russian:\n\n\n'+source
    # UTF-8 bytes are a deliberately conservative upper estimate, not a tokenizer count.
    budget=config.num_ctx-config.num_predict-256
    if len((intro+suffix).encode('utf8'))>budget:
        raise ValueError('Prompt exceeds conservative context budget; prepare smaller blocks or a larger context')
    context=context[:800]
    while context:
        candidate=intro+'Background only, do not translate: '+context+'\n'+suffix
        if len(candidate.encode('utf8'))<=budget: return candidate
        context=context[:len(context)//2]
    return intro+suffix


class Ollama:
    def __init__(self,config):
        self.config=config
        # A trial launcher may route the ordinary local server to its owned
        # instance. Keep saved job configuration and explicit endpoints intact.
        address=config.base_url
        if address.rstrip('/') in ('http://127.0.0.1:11434','http://localhost:11434','http://[::1]:11434'):
            address=os.environ.get('BOOK_TRANSLATOR_OLLAMA_URL') or address
        self.trial_override=address!=config.base_url
        u=urllib.parse.urlsplit(address)
        if (u.scheme!='http' or u.hostname not in ('localhost','127.0.0.1','::1') or
                u.username or u.password or u.path not in ('','/') or u.query or u.fragment):
            raise ValueError('Only a local HTTP Ollama address is allowed')
        self.url=address.rstrip('/')
        opener=urllib.request.OpenerDirector()
        for h in (urllib.request.ProxyHandler({}),urllib.request.HTTPHandler(),
                  NoRedirect(),urllib.request.HTTPDefaultErrorHandler(),urllib.request.HTTPErrorProcessor()):
            opener.add_handler(h)
        self.opener=opener

    def request(self,path,payload=None):
        body=json.dumps(payload).encode('utf8') if payload is not None else None
        req=urllib.request.Request(self.url+path,data=body,headers={'Content-Type':'application/json'})
        for attempt in range(self.config.retries):
            try:
                with self.opener.open(req,timeout=self.config.timeout) as r:
                    data=r.read(32*1024*1024+1)
                    if len(data)>32*1024*1024: raise TranslationError('Ollama response is too large')
                    return json.loads(data)
            except urllib.error.HTTPError as e:
                if e.code not in (408,429,500,502,503,504) or attempt+1==self.config.retries:
                    if self.trial_override and e.code in (408,429,500,502,503,504):
                        raise TrialConnectionError('Q8 trial transport unavailable: HTTP '+str(e.code)) from e
                    raise TranslationError(f'Ollama HTTP {e.code}; check model and server') from e
            except (urllib.error.URLError,TimeoutError,OSError,http.client.HTTPException) as e:
                if attempt+1==self.config.retries:
                    if self.trial_override:
                        raise TrialConnectionError('Q8 trial transport unavailable: connection failed or timed out; progress is saved') from e
                    raise TranslationError('Ollama is unavailable or request timed out; progress is saved') from e
            except (ValueError,KeyError) as e:
                raise TranslationError('Invalid JSON response from Ollama') from e
            time.sleep(min(2**attempt,4))
        raise TranslationError('Ollama request failed')

    def models(self):
        return self.request('/api/tags').get('models',[])

    def identity(self,model):
        for entry in self.models():
            if entry.get('name')==model or entry.get('model')==model:
                digest=entry.get('digest')
                if not digest: raise TranslationError('Ollama did not supply a model digest')
                return digest
        raise TranslationError(f'Model {model} is not installed. Install it explicitly with ollama pull {model}')

    def translate(self,source,context='',terms=(),max_output=None):
        if URL_RE.fullmatch(source):return source,{'preserved_url':True}
        shield=URLProtection(source);source=shield.masked
        output_limit=min(self.config.num_predict,max_output) if max_output is not None else self.config.num_predict
        prompt=build_prompt(source,context,terms,self.config)
        recovery=None;failed_attempts=[]
        for attempt in range(2):
            data=self.request('/api/chat',{'model':self.config.model,'stream':False,
                 'messages':[{'role':'user','content':prompt}],
                 'options':{'temperature':self.config.temperature if attempt==0 else 0.2,'num_ctx':self.config.num_ctx,
                            'num_predict':output_limit,'seed':42+attempt,
                            **({'repeat_penalty':1.1} if attempt else {})}})
            if not isinstance(data,dict) or not isinstance(data.get('message'),dict):
                raise TranslationError('Invalid model response: expected a message object')
            text=data['message'].get('content')
            reason='length' if data.get('done_reason')=='length' else (
                'prompt_echo' if isinstance(text,str) and 'editor_comment' in assess(source,text) else None)
            if reason:
                failed_attempts.append({'reason':reason,'response':text,'prompt':prompt})
            if reason and attempt==0:
                recovery=reason
                prompt=build_prompt(source,'',[],self.config,minimal=True)
                continue
            break
        if data.get('done') is not True or data.get('done_reason')!='stop':
            if data.get('done_reason')=='length':
                raise GenerationLimitError('Модель дважды достигла лимита ответа; блок оставлен для повторной обработки',
                                           {'failed_attempts':failed_attempts})
            raise TranslationError('Generation did not finish normally: '+str(data.get('done_reason')))
        text=data.get('message',{}).get('content')
        if not isinstance(text,str) or not text.strip(): raise TranslationError('Empty translation rejected')
        details={k:data.get(k) for k in ('model','done_reason','prompt_eval_count','eval_count','total_duration')}
        details['prompt']=prompt
        if recovery:
            details['recovery_reason']=recovery
            details['failed_attempts']=failed_attempts
            details['context_and_glossary_omitted_on_retry']=True
        try:text=shield.restore(text.strip())
        except ValueError as error:raise TranslationError(str(error)) from error
        return text,details
