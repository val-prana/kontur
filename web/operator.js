'use strict';
const $=id=>document.getElementById(id);
const labels={new:'Новая',in_progress:'В работе',done:'Готово'};
const next={new:'in_progress',in_progress:'done'};
let user=null, records=[], selected=null, current=null;
const date=n=>new Date(n*1000).toLocaleString('ru-RU');
function notice(text,error=false){$('notice').textContent=text;$('notice').dataset.error=String(error);}
function loggedOut(){user=null;records=[];selected=null;current=null;$('dashboard').hidden=true;$('login-view').hidden=false;$('logout').hidden=true;$('identity').textContent='';$('password').value='';$('request-list').replaceChildren();$('messages').replaceChildren();$('history').replaceChildren();$('detail-title').textContent='';$('detail-body').textContent='';$('owner').textContent='';$('detail').hidden=true;$('create-form').reset();$('message-form').reset();}
async function api(path,body){
 const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),8000);
 try{const response=await fetch('/api'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal});
 const data=await response.json();if(!response.ok){if(response.status===401&&path!='/login')loggedOut();const error=new Error(data.error||'Запрос не выполнен.');error.field=data.field;error.status=response.status;throw error;}return data;
 }catch(error){if(error.name==='AbortError'||error instanceof TypeError)throw new Error('Нет ответа сервера. Проверьте, что терминал с сервером открыт, и повторите действие.');throw error;}finally{clearTimeout(timer);}
}
function badge(status){const el=document.createElement('span');el.className='badge';el.dataset.status=status;el.textContent=labels[status]||status;return el;}
function renderList(){const list=$('request-list');list.replaceChildren();const filter=$('filter').value;const visible=records.filter(r=>!filter||r.status===filter);$('list-state').textContent=visible.length?'Найдено: '+visible.length:'Здесь пока нет заявок.';
 for(const r of visible){const button=document.createElement('button');button.className='request-item';button.setAttribute('aria-current',String(r.id===selected));const title=document.createElement('strong');title.textContent='#'+r.id+' · '+r.title;const meta=document.createElement('small');meta.textContent=(user.role==='operator'?r.owner_label+' · ':'')+date(r.updated_at);button.append(title,badge(r.status),meta);button.addEventListener('click',()=>openRequest(r.id).catch(e=>notice(e.message,true)));list.append(button);}}
async function refresh(){const data=await api('/requests');records=data.requests;renderList();if(selected&&records.some(r=>r.id===selected))await openRequest(selected);}
async function openRequest(id){const data=await api('/requests/'+id);selected=id;current=data.request;renderList();$('create-panel').hidden=true;$('detail').hidden=false;$('detail-title').textContent='#'+id+' · '+current.title;$('detail-status').textContent=labels[current.status];$('detail-status').dataset.status=current.status;$('detail-body').textContent=current.body;$('owner').textContent='Клиент: '+current.owner_label;
 $('history').replaceChildren();for(const h of data.history){const li=document.createElement('li');li.textContent=labels[h.status]+' · '+h.actor_label+' · '+date(h.created_at);$('history').append(li);}
 $('messages').replaceChildren();if(!data.messages.length){const p=document.createElement('p');p.className='hint';p.textContent='Сообщений пока нет. Можно задать вопрос по этой заявке.';$('messages').append(p);}
 for(const m of data.messages){const wrap=document.createElement('article');wrap.className='message';const who=document.createElement('strong');who.textContent=m.author_label;const text=document.createElement('p');text.textContent=m.text;const time=document.createElement('small');time.textContent=date(m.created_at);wrap.append(who,text,time);$('messages').append(wrap);}
 $('message-form').hidden=current.status==='done';$('closed').hidden=current.status!=='done';$('status-panel').hidden=user.role!=='operator'||!next[current.status];$('advance').textContent=next[current.status]?'Перевести: '+labels[next[current.status]]:'';
}
function clearErrors(){for(const id of ['login-error','title-error','body-error','text-error'])$(id).textContent='';}
async function formAction(form,action){clearErrors();const button=form.querySelector('button');button.disabled=true;try{await action();}catch(error){const field=error.field&&$(error.field+'-error');if(field){field.textContent=error.message;$(error.field).focus();}else if(form.id==='login-form')$('login-error').textContent=error.message;else notice(error.message,true);}finally{button.disabled=false;}}
function enter(u){user=u;$('login-view').hidden=true;$('dashboard').hidden=false;$('logout').hidden=false;$('identity').textContent=u.label;$('dash-title').textContent=u.role==='operator'?'Заявки клиентов':'Мои заявки';$('create-panel').hidden=u.role!=='client';$('new-request').hidden=u.role!=='client';$('password').value='';}
$('login-form').addEventListener('submit',event=>{event.preventDefault();formAction(event.currentTarget,async()=>{const data=await api('/login',{login:$('login').value.trim(),password:$('password').value});enter(data.user);notice('Вход выполнен.');await refresh();});});
$('create-form').addEventListener('submit',event=>{event.preventDefault();formAction(event.currentTarget,async()=>{const data=await api('/requests',{title:$('title').value.trim(),body:$('body').value.trim()});$('create-form').reset();await refresh();await openRequest(data.id);notice('Заявка #'+data.id+' сохранена.');});});
$('message-form').addEventListener('submit',event=>{event.preventDefault();formAction(event.currentTarget,async()=>{await api('/requests/'+selected+'/messages',{text:$('text').value.trim()});$('message-form').reset();await refresh();notice('Сообщение сохранено.');});});
$('filter').addEventListener('change',renderList);
$('new-request').addEventListener('click',()=>{selected=null;current=null;$('detail').hidden=true;$('create-panel').hidden=false;renderList();$('title').focus();});
$('refresh').addEventListener('click',()=>refresh().then(()=>notice('Список обновлён.')).catch(e=>notice(e.message,true)));
$('advance').addEventListener('click',async()=>{const button=$('advance');button.disabled=true;try{await api('/requests/'+selected+'/status',{status:next[current.status]});await refresh();notice('Статус сохранён.');}catch(e){notice(e.message,true);}finally{button.disabled=false;}});
$('logout').addEventListener('click',async()=>{try{await api('/logout',{});loggedOut();notice('Вы вышли из портала.');$('login').focus();}catch(e){notice(e.message,true);}});
api('/me').then(async data=>{enter(data.user);await refresh();}).catch(error=>{loggedOut();if(error.status!==401)notice(error.message,true);});
