'use strict';
const assert=require('assert'),fs=require('fs'),vm=require('vm');
class Element {
 constructor(){this.children=[];this.dataset={};this.textContent='';this.hidden=false;this.value='all';this.listeners={};this.classList={add(){},remove(){}};}
 append(...nodes){this.children.push(...nodes);}
 replaceChildren(...nodes){this.children=nodes;}
 addEventListener(name,fn){this.listeners[name]=fn;}
}
const elements=new Map(),documentListeners={},windowListeners={},requests=[];
const get=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
const payload=(cursor=3,alert=null)=>({sampled_at:1700000005,stream:'process-a',cursor,gap:false,items:[{cursor:1,at:1700000000,kind:'started',data:{}},{cursor:2,at:1700000001,kind:'event',data:{event:'ButtonPressed',button:7}},{cursor:3,at:1700000002,kind:'alert_opened',data:{kind:'help_requested'}}],health:{runtime:'READY',handset:'up',audio:'available',hid:'active',lighting:'available',lit_channels:2},mode:'safety_stop',alert});
let response=payload(3,{kind:'help_requested'}),status=200;
const deadline=Date.UTC(2031,4,12,14,45)/1000;
response.health.story_renewal={state:'renew',expires_at:deadline};
const context=vm.createContext({document:{hidden:false,getElementById:get,createElement:()=>new Element(),addEventListener:(k,v)=>documentListeners[k]=v},window:{addEventListener:(k,v)=>windowListeners[k]=v},Date,URLSearchParams,AbortController,setTimeout:()=>1,clearTimeout(){},fetch:async(url,options)=>{requests.push({url,options});return {ok:status===200,status,json:async()=>url==='/stand/operator/session-journal'?{mode:'off',events:[],error:null,unsaved:false}:response};},WebSocket:class{constructor(){throw Error('operator must never own a websocket');}}});
vm.runInContext(fs.readFileSync('app/foundation/console/operator.js','utf8'),context);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const text=node=>node.textContent+' '+node.children.map(text).join(' ');
(async()=>{
 await flush();
 assert.strictEqual(get('operator-alert').dataset.active,'true');
 assert.strictEqual(get('operator-alert-badge').hidden,false);
 assert.strictEqual(get('operator-alert-badge').textContent,'СРОЧНЫЙ СИГНАЛ');
 assert.strictEqual(get('operator-story-renewal').hidden,true);
 assert.match(get('operator-story-detail').textContent,/17:45 МСК/);
 assert(text(get('operator-timeline')).includes('Нажата кнопка 7'));
 assert(text(get('operator-timeline')).includes('Доставка и помощь не подтверждены'));
 assert.strictEqual(get('operator-connection').textContent,'На связи');
 assert.strictEqual(get('operator-updated').textContent,'Обновлено 01:13:25 МСК','sample time must use the same server clock as event times');
 assert(requests.every(r=>(r.url.startsWith('/stand/operator?')||r.url==='/stand/operator/session-journal')&&!r.options.method));
 assert(requests.every(r=>r.options.credentials==='same-origin'&&r.options.cache==='no-store'));
 get('operator-filter').value='alerts';get('operator-filter').listeners.change();
 assert(!text(get('operator-timeline')).includes('Нажата кнопка'));
 assert(text(get('operator-timeline')).includes('Запрошена помощь'));
 status=401;await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-alert').dataset.stale,'true');
 assert.strictEqual(get('operator-alert').dataset.active,'true','disconnect must not claim resolution');
 assert(text(get('operator-error')).includes('Нет доступа'));
 assert.match(get('operator-health-title').textContent,/устарели/);
 status=200;response=payload(4,null);response.items=[{cursor:4,at:1700000003,kind:'alert_ended',data:{kind:'help_requested',adult_acknowledged:false}}];
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-alert').dataset.active,'false');
 assert.strictEqual(get('operator-health-title').textContent,'Состояние компонентов');
 assert.strictEqual(get('operator-alert-badge').hidden,true);
 // The shared badge style has an explicit display and overrides the browser's hidden default.
 assert.match(fs.readFileSync('app/foundation/console/operator.css','utf8'),
              /\.operator-alert\s+\.badge\[hidden\]\s*\{\s*display:\s*none\s*;/);
 assert.strictEqual(get('operator-alert').dataset.stale,'false');
 assert(text(get('operator-timeline')).includes('Подтверждения помощи взрослого нет'));
 assert(requests.at(-1).url.includes('after=3'));
 response={...payload(1,null),stream:'process-b',gap:true,items:[{cursor:1,at:1700000004,kind:'started',data:{}}]};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-gap').hidden,false);
 assert(!text(get('operator-timeline')).includes('Запрошена помощь'));
 windowListeners.pagehide();windowListeners.pageshow();await flush();
 assert.strictEqual(get('operator-connection').textContent,'На связи','return from browser page cache resumes polling');
 assert.strictEqual(requests.filter(r=>r.url.startsWith('/stand/operator?')).length,5,'technical monitor keeps its own polling cadence');
 assert.strictEqual(requests.filter(r=>r.url==='/stand/operator/session-journal').length,5,'private journal is polled separately');

 // Verify 4-state top status: disconnected -> idle -> active -> offline
 status=200;
 response={...payload(5,null),mode:'idle',health:{hardware_mode:'physical',phone_connected:false,runtime:'DEGRADED',handset:'down',audio:'unavailable',hid:'device_unavailable',lighting:'unavailable',lit_channels:0,venue_context:'clinical'},items:[]};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Телефон не подключён');
 assert.strictEqual(get('operator-venue-badge').textContent,'Клиника «Наше Здоровье» · Санкт-Петербург');
 // A failed microphone is not evidence that the whole phone was disconnected.
 const ok={hardware_mode:'physical',phone_connected:false,handset:'down',hid:'active',
     runtime:'DEGRADED',audio:'available',lighting:'available',audio_input_ready:true,audio_output_ready:true};
 for(const [change,expected] of [[{audio_input_ready:false},'микрофон'],[{audio_output_ready:false},'динамик'],
   [{hid:'input_desynchronized'},'кнопки и трубку'],[{lighting:'unavailable'},'подсветку']]){
  response={...payload(5,null),mode:'idle',health:{...ok,...change},items:[]};
  await get('operator-refresh').listeners.click();await flush();
  assert.strictEqual(get('operator-primary-state').textContent,'Телефон не готов');
  assert(get('operator-alert-text').textContent.includes(expected));
  assert(!text(get('operator-health')).includes('Не подключён по USB'));
  assert(!text(get('operator-health')).includes('PRIVATE'));
 }
 const stalled={...ok,lighting:'unavailable',lighting_check:'write_timeout',
   audio_input_ready:false,audio_output_ready:false,audio:'unavailable',lit_channels:7};
 for (const [check,title,action] of [
  ['checking','Проверяем подсветку',/Дождитесь/],
  ['write_timeout','Сбой подсветки',/передать команды/],
  ['transport','Сбой подсветки',/кабель/],
  ['PRIVATE','Телефон не готов',/подсветку/],
 ]) {
  response={...payload(5,null),health:{...stalled,lighting_check:check},items:[]};
  await get('operator-refresh').listeners.click();await flush();
  assert.strictEqual(get('operator-primary-state').textContent,title);
  assert.match(get('operator-alert-text').textContent,action);
  assert.strictEqual(get('operator-alert').dataset.device,'limited');
  assert.doesNotMatch(get('operator-handset-state').textContent,/снимите/i);
  assert.doesNotMatch(text(get('operator-health')),/7 из 18|PRIVATE/);
  if(check!=='PRIVATE')assert.doesNotMatch(get('operator-alert-text').textContent,/микрофон|динамик/);
 }
 response={...payload(5,null),health:{...ok,handset:'up',runtime:'READY',phone_connected:true},items:[]};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Сеанс остановлен');
 assert.strictEqual(get('operator-handset-state').textContent,'Положите трубку');
 for(const [alert,notice,title] of [
  [{kind:'help_requested'},null,/Подойдите к ребёнку/],
  [{kind:'urgent_safety'},null,/Подойдите к ребёнку/],
  [{kind:'help_button'},null,/нажал помощь/],
  [null,{kind:'child_complaint'},/жалоба ребёнка/],
 ]) {
  response={...payload(5,alert),health:stalled,non_critical_alert:notice,items:[]};
  await get('operator-refresh').listeners.click();await flush();
  assert.match(get('operator-alert-title').textContent,title);
  assert.strictEqual(get('operator-alert').dataset.device,'');
  assert.doesNotMatch(get('operator-alert-text').textContent,/кабель|питание|продолжает работу|не заблокирован/);
  assert.doesNotMatch(get('operator-handset-state').textContent,/положите|снимите/i);
 }
 response={...payload(5,null),mode:'awaiting_handset',health:{...ok,phone_connected:true,runtime:'READY',pickup_hint:null},items:[]};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Ждём подъёма трубки');
 assert.match(get('operator-handset-state').textContent,/выбор сохранён/i);
 response={...payload(5,{kind:'urgent_safety'}),mode:'safety_stop',health:{...ok,audio_input_ready:false},items:[]};
 await get('operator-refresh').listeners.click();await flush();
 assert(get('operator-alert-title').textContent.includes('Подойдите к ребёнку'));
 assert.doesNotMatch(get('operator-alert-text').textContent,/микрофон|питание/);
 assert.match(get('operator-primary-state').textContent,/активна.*ограничения/);
 response={...payload(6,null),mode:'idle',health:{hardware_mode:'physical',phone_connected:true,runtime:'READY',handset:'down',audio:'available',hid:'active',lighting:'available',lit_channels:1,venue_context:'exhibition'},items:[]};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Ожидание');
 assert.strictEqual(get('operator-venue-badge').textContent,'Клиника «Наше Здоровье» · Санкт-Петербург');
 response={...payload(7,{kind:'urgent_safety'}),mode:'safety_stop',health:{hardware_mode:'physical',phone_connected:true,runtime:'READY',handset:'up',audio:'available',hid:'active',lighting:'available',lit_channels:2},items:[]};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Сессия активна');
 assert(get('operator-alert-title').textContent.includes('Подойдите к ребёнку'));
 const urgentTitle=get('operator-alert-title').textContent;
 for(const incomplete of [undefined,{kind:'unrecognized'}]) {
  response=payload(8,null);
  if(incomplete)response.alert=incomplete;else delete response.alert;
  await get('operator-refresh').listeners.click();await flush();
  assert.strictEqual(get('operator-alert').dataset.stale,'true');
  assert.strictEqual(get('operator-alert-title').textContent,urgentTitle);
  assert.strictEqual(get('operator-alert-badge').hidden,false);
 }
 response={...payload(8),mode:'idle',health:{hardware_mode:'physical'}};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Нет данных об устройстве');
 assert.strictEqual(get('operator-alert').dataset.stale,'false');
 response={...response,health:{hardware_mode:'physical',phone_connected:true,runtime:'DEGRADED'}};
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Проверьте готовность');
 status=503;await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-primary-state').textContent,'Нет связи');
 assert.strictEqual(get('operator-alert-title').textContent,'Нет свежих данных о сигналах');
 assert.strictEqual(get('operator-handset-state').textContent,'Положение трубки неизвестно');
 status=200;
 for (const [state,visible] of [['dated',false],['renew',true],['expired',true],['unverified',true]]) {
  response=payload(9,null);
  response.mode='idle';
  response.health.story_renewal={state,expires_at:deadline};
  await get('operator-refresh').listeners.click();await flush();
  assert.strictEqual(get('operator-story-renewal').hidden,!visible);
  if(state==='unverified')assert.match(get('operator-story-renewal').textContent,/Проверьте допуск/);
  else if(visible)assert.match(get('operator-story-renewal').textContent,/17:45 МСК/);
  assert.strictEqual(get('operator-alert').dataset.active,'false');
 }
 status=503;
 await get('operator-refresh').listeners.click();await flush();
 assert.strictEqual(get('operator-story-detail').textContent,'');
 assert.strictEqual(get('operator-story-renewal').hidden,true);
console.log('operator console: private read-only polling, filters, offline stale alert, resolution, restart gap and page-cache return passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
