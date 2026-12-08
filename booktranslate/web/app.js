'use strict';
const csrf=document.querySelector('meta[name=translator-csrf]').content;
const $=s=>document.querySelector(s);
const labels={running:'В работе',queued:'В очереди',complete:'Готово',warning:'Готово с замечаниями',incomplete:'Перевод неполный',error:'Обработка остановлена',paused:'Можно продолжить',cancelled:'Отменено'};
const stageNames={prepare:'Подготовка',translate:'Перевод',review:'Проверка и исправления',repair:'Восстановление',proofread:'Финальная вычитка',verify:'Сборка и проверка'};
let chosenFile=null,busy=false,lastState='',focusId=null;
function el(tag,cls,text){const node=document.createElement(tag);if(cls)node.className=cls;if(text!==undefined)node.textContent=text;return node;}
function duration(value){if(value===null||value===undefined)return 'не измерялось';const s=Math.round(value),h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?`${h} ч ${m} мин`:m?`${m} мин ${s%60} с`:`${s} с`;}
function number(n){return Number(n||0).toLocaleString('ru-RU');}
function notice(message,error=false){const n=$('#notice');n.hidden=false;n.textContent=message;n.className=error?'error':'';}
async function api(url,options={}){const response=await fetch(url,{...options,headers:{'X-Translator-CSRF':csrf,...options.headers}});const data=await response.json();if(!response.ok)throw Error(data.error||'Не удалось выполнить действие.');return data;}
async function action(url){try{const data=await api(url,{method:'POST'});if(data.focus_id)focusId=data.focus_id;notice(data.message||'Готово.');await refresh(true);}catch(e){notice(e.message,true);}}
function link(text,url,primary=false){const a=el('a','action'+(primary?' emphasis':''),text);a.href=url;a.target='_blank';a.rel='noopener';return a;}
function stat(container,label,value){const row=el('div','stat-line');row.append(el('span','',label),el('b','',value));container.append(row);}
function card(book){const article=el('article','book');article.id=book.id;
  const top=el('div','book-top'),format=el('span','format',(book.volume?.format||book.source?.split('.').pop()||'').toUpperCase()),info=el('div','book-info');
  info.append(el('h3','',book.name));const sub=el('p','book-sub',book.volume?.source_pages?`${book.volume.source_pages} страниц исходника · PDF`:book.volume?.total_blocks?`${number(book.volume.total_blocks)} текстовых блоков · EPUB`:'Подготовим книгу и сохраним прогресс');info.append(sub);top.append(format,info,el('span','badge '+book.status,labels[book.status]||book.status));article.append(top);
  if(book.status==='running'){const area=el('div','progress-area'),line=el('div','progress-top'),title=el('strong');title.append(el('span','step-label',`Этап ${book.step||1} из 6`),document.createTextNode(book.stage));line.append(title,el('span','',book.percent!==null&&book.phase!=='verify'?`${book.percent}%`:'Выполняется'));const track=el('div','track'+((!book.total||book.phase==='verify')?' indeterminate':''));track.setAttribute('role','progressbar');track.setAttribute('aria-label',book.stage);if(book.total&&book.phase!=='verify'){track.setAttribute('aria-valuenow',book.percent);track.setAttribute('aria-valuemin','0');track.setAttribute('aria-valuemax','100');}const fill=el('div','fill');fill.style.width=(book.percent||0)+'%';track.append(fill);area.append(line,track,el('p','progress-note',book.phase==='verify'?'Проверяем текст, изображения, ссылки и готовый файл.':book.total?`Обработано ${number(book.done)} из ${number(book.total)} фрагментов. Прогресс сохраняется.`:'Читаем документ и готовим перевод.'));article.append(area);}
  if(book.status==='queued')article.append(el('p','queue-note','Начнётся автоматически, когда освободится модель. Книги обрабатываются по одной.'));
  if(book.status==='paused')article.append(el('p','queue-note','Сохранённое задание можно продолжить с прежнего места.'));
  if(book.status==='cancelled')article.append(el('p','queue-note','Перевод отменён. Прогресс и исходный файл сохранены.'));
  if(book.status==='error')article.append(el('p','result-note error',book.error||'Работа остановилась. Сохранённый прогресс доступен для продолжения.'));
  if(book.status==='warning')article.append(el('p','result-note',`Файл собран и проверен. Осталось ${number(book.review_units)} отмеченных фрагментов для сверки.`));
  if(book.status==='incomplete')article.append(el('p','result-note',`Файл собран, но ${number(book.untranslated_units)} фрагмента сохранены на языке оригинала. Это ещё не полный перевод.`));
  if(book.status==='complete')article.append(el('p','result-note','Книга собрана, автоматические проверки пройдены. Полная человеческая вычитка не выполнялась.'));
  const actions=el('div','book-actions');
  if(book.output){actions.append(link('Открыть книгу',`/api/jobs/${book.id}/book`,true));const folder=el('button','action','Открыть папку');folder.onclick=()=>action(`/api/jobs/${book.id}/folder`);actions.append(folder);}
  const report=book.reports?.['proofread-report.html']?'proofread-report.html':book.reports?.['workflow-report.html']?'workflow-report.html':book.reports?.['review.html']?'review.html':null;
  if(report)actions.append(link('Посмотреть замечания',`/files/${book.id}/${report}`));
  if(book.status==='running'){
    if(book.stopping){const wait=el('button','action','Останавливается…');wait.disabled=true;actions.append(wait);}
    else{
      const stopBtn=el('button','action','Остановить');stopBtn.onclick=()=>action(`/api/books/${encodeURIComponent(book.id)}/stop`);
      const cancelBtn=el('button','action cancel','Отменить');cancelBtn.onclick=()=>action(`/api/books/${encodeURIComponent(book.id)}/cancel`);
      actions.append(stopBtn,cancelBtn);
    }
  }
  if(book.status==='queued'){const cancelBtn=el('button','action cancel','Отменить');cancelBtn.onclick=()=>action(`/api/books/${encodeURIComponent(book.id)}/cancel`);actions.append(cancelBtn);}
  if(['error','paused','cancelled'].includes(book.status)){
    const label=book.status==='paused'?'Продолжить':book.status==='cancelled'?'Возобновить':'Повторить попытку';
    const button=el('button','action emphasis',label);button.onclick=()=>action(book.id.startsWith('auto-')?`/api/jobs/${book.id}/resume`:`/api/tasks/${book.task_id}/retry`);actions.append(button);
    if(book.status!=='cancelled'){const cancelBtn=el('button','action cancel','Отменить');cancelBtn.onclick=()=>action(`/api/books/${encodeURIComponent(book.id)}/cancel`);actions.append(cancelBtn);}
  }
  if(actions.children.length)article.append(actions);
  const details=el('details','details');const summary=el('summary','','Подробности и статистика');details.append(summary);const body=el('div','details-body'),timing=el('div'),volume=el('div');
  stat(timing,book.timing?.partial?'Измеренное активное время':'Активное время',duration(book.timing?.active_seconds));
  for(const [key,label] of Object.entries(stageNames))stat(timing,label,duration(book.timing?.stage_seconds?.[key]));
  if(book.volume?.source_pages)stat(volume,'Страниц в исходном PDF',number(book.volume.source_pages));
  if(book.volume?.output_pages)stat(volume,'Страниц в готовом PDF',number(book.volume.output_pages));
  if(book.volume?.total_blocks)stat(volume,'Текстовых блоков',number(book.volume.total_blocks));
  if(book.volume?.format==='epub')stat(volume,'Условный объём',`${number(book.volume.estimated_text_pages)} стр. по 1800 знаков`);
  if(book.model)stat(volume,'Модель',book.model);
  if(book.glossary_terms!==undefined)stat(volume,'Терминов в словаре книги',number(book.glossary_terms));
  if(book.timing?.reason)volume.append(el('p','',book.timing.reason));
  const path=el('p','',book.source);path.title='Исходный файл';volume.append(path);
  if(book.has_log)volume.append(link('Открыть журнал',`/api/logs/${book.task_id||book.id}`));
  body.append(timing,volume);details.append(body);article.append(details);return article;
}
async function refresh(force=false){try{const data=await api('/api/state'),key=JSON.stringify(data);$('#connection').hidden=true;$('#updated').textContent='Обновлено '+new Date().toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'});$('#glossary-info').textContent=`Глоссарий: продукт · системный анализ · AI / ML${data.glossary_terms?' · '+number(data.glossary_terms)+' терминов':''}`;if(force||key!==lastState){const opened=new Set([...document.querySelectorAll('.book details[open]')].map(d=>d.closest('.book').id));if(data.books.length){const fragment=document.createDocumentFragment();for(const book of data.books)fragment.append(card(book));$('#books').replaceChildren(fragment);for(const id of opened){const item=document.getElementById(id);if(item)item.querySelector('details').open=true;}}$('#book-count').textContent=data.books.length?`${data.books.length} в списке${data.pending?' · '+data.pending+' в очереди интерфейса':''}`:'';lastState=key;}if(focusId){document.getElementById(focusId)?.scrollIntoView({behavior:'smooth',block:'nearest'});focusId=null;}}catch(e){const c=$('#connection');c.hidden=false;c.textContent='Нет связи с локальным переводчиком. Снова откройте «Открыть переводчик.cmd». Сохранённый прогресс не потерян.';}}
$('#choose').onclick=()=>$('#source-file').click();
$('#source-file').onchange=()=>{chosenFile=$('#source-file').files[0]||null;if(chosenFile){$('#source-path').value=chosenFile.name;$('#file-note').textContent=`Выбран файл: ${chosenFile.name}. Он будет сохранён локально для продолжения работы.`;}};
$('#source-path').oninput=()=>{chosenFile=null;$('#source-file').value='';$('#file-note').textContent='Можно вставить полный путь или выбрать файл. Word пока не поддерживается.';};
$('#start-form').onsubmit=async event=>{event.preventDefault();if(busy)return;if(!chosenFile&&!$('#source-path').value.trim()){notice('Укажите путь или выберите PDF/EPUB.',true);return;}busy=true;$('#start').disabled=true;try{let result;if(chosenFile){const data=new FormData();data.append('file',chosenFile);result=await api('/api/upload',{method:'POST',body:data});}else result=await api('/api/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:$('#source-path').value})});focusId=result.focus_id;notice(result.message||'Книга добавлена в очередь.');await refresh(true);}catch(e){notice(e.message,true);}finally{busy=false;$('#start').disabled=false;}};
refresh();setInterval(refresh,3000);
