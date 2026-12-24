'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');

class Element {
  constructor(){this.children=[];this.dataset={};this.hidden=false;this.listeners={};this.value='all';this._text='';this._scroll=0;this.clientHeight=180;this.classList={add(){},remove(){}};}
  set textContent(value){this._text=String(value);this.children=[];}
  get textContent(){return this._text;}
  set innerHTML(_){throw Error('Journal must never interpret HTML');}
  append(...nodes){this.children.push(...nodes);}
  replaceChildren(...nodes){this.children=nodes;this._text='';}
  addEventListener(name,fn){this.listeners[name]=fn;}
  focus(){this.focused=true;}
  get scrollHeight(){return Math.max(this.clientHeight,this.children.length*90);}
  get scrollTop(){return this._scroll;}
  set scrollTop(value){this._scroll=Math.max(0,Math.min(value,this.scrollHeight-this.clientHeight));}
}
const text=node=>node.textContent+' '+node.children.map(text).join(' ');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const at='2026-12-02T15:00:00+00:00';
const event=(sequence,extra={})=>({sequence,at,kind:'input',source:'voice',recognized:true,text:`synthetic ASR ${sequence}`,...extra});

async function main(){
  const elements=new Map(),requests=[],documentListeners={},windowListeners={};
  const get=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  let journal={mode:'off',events:[],error:null,unsaved:false},journalStatus=200,journalReject=false;
  const monitor={sampled_at:1700000005,stream:'monitor-a',cursor:1,gap:false,items:[{cursor:1,at:1700000000,kind:'event',data:{event:'ButtonPressed',button:7}}],health:{},mode:'idle',alert:null};
  const context=vm.createContext({document:{hidden:false,getElementById:get,createElement:()=>new Element(),addEventListener:(key,fn)=>documentListeners[key]=fn},window:{addEventListener:(key,fn)=>windowListeners[key]=fn},Date,URLSearchParams,AbortController,setTimeout:()=>1,clearTimeout(){},fetch:async(url,options)=>{
    requests.push({url,options});
    if(url==='/stand/operator/session-journal'){
      if(journalReject)throw Error('SYNTHETIC_PRIVATE_INTERNAL_FAILURE');
      return {ok:journalStatus===200,status:journalStatus,json:async()=>structuredClone(journal)};
    }
    assert(url.startsWith('/stand/operator?'),'Only the two private operator reads are allowed');
    return {ok:true,status:200,json:async()=>structuredClone(monitor)};
  },WebSocket:class{constructor(){throw Error('Journal cannot own a websocket');}},localStorage:new Proxy({},{get(){throw Error('No journal in localStorage');}}),sessionStorage:new Proxy({},{get(){throw Error('No journal in sessionStorage');}})});
  vm.runInContext(fs.readFileSync('app/foundation/console/operator.js','utf8'),context);
  const refresh=async()=>{await get('operator-refresh').listeners.click();await flush();};
  await flush();
  assert(requests.some(r=>r.url==='/stand/operator/session-journal'),'The journal must use its authenticated endpoint');
  assert.equal(get('operator-journal-content').hidden,true);
  assert.match(text(get('operator-journal-status')),/выключен/);
  assert.match(text(get('operator-timeline')),/Нажата кнопка 7/);

  journal={mode:'session',visit_id:'synthetic-visit-a',events:[event(2,{kind:'playback',state:'started',response_id:'reply_a'}),event(1)],error:null,unsaved:false};
  await refresh();
  const feed=get('operator-journal-feed');
  assert.equal(get('operator-journal-content').hidden,false);
  assert.match(text(get('operator-journal-status')),/памяти/);
  assert.equal(feed.children.length,2);
  assert.match(text(feed.children[0]),/ASR/);
  assert.match(text(feed.children[0]),/ошиб|не подтвержд/);
  assert.match(text(feed.children[0]),/synthetic ASR 1/);
  assert.match(text(feed.children[1]),/Воспроизведение началось/);
  assert(!text(get('operator-timeline')).includes('synthetic ASR'),'Private journal must not enter the technical timeline');
  assert.equal(feed.children[0].children[0].dateTime,new Date(at).toISOString());
  const originalRow=feed.children[0];await refresh();
  assert.equal(feed.children[0],originalRow,'Unchanged polling must not disturb readers or focused text');

  const hostile='<img src=x onerror=alert(1)> SYNTHETIC_PRIVATE_TEXT';
  journal={mode:'file',visit_id:'synthetic-visit-a',events:[
    event(1,{text:hostile}),
    event(2,{kind:'input',source:'voice',recognized:false,text:undefined}),
    event(3,{kind:'output',source:'dialogue',state:'planned',text:hostile,response_id:'reply_b'}),
    event(4,{kind:'playback',state:'completed',response_id:'reply_b'}),
    event(5,{kind:'playback',state:'cancelled',response_id:'reply_c'}),
    event(6,{kind:'game',phase:'question',game_id:'quiz',game_name:'Вопросы Мишки',round:2,question:hostile}),
    event(7,{kind:'game',phase:'result',game_id:'quiz',answer:'семь',result:'incorrect'}),
  ],error:null,unsaved:false};
  await refresh();
  assert.match(text(get('operator-journal-status')),/Локальн/);
  assert(text(feed).includes(hostile),'Markup must be shown as literal text');
  assert.match(text(feed.children[1]),/Речь не разобрана/);
  assert.match(text(feed.children[2]),/Запланирован/);
  assert.match(text(feed.children[3]),/Воспроизведение завершилось/);
  assert(!text(feed.children[3]).includes('услышал'),'Completion is not proof of hearing');
  assert.match(text(feed.children[4]),/отменено/);
  assert.match(text(feed.children[5]),/Вопросы Мишки/);
  assert.match(text(feed.children[5]),/Раунд.*2/);
  assert.match(text(feed.children[6]),/Неверно/);

  feed.scrollTop=0;feed.listeners.scroll();
  const readingRow=feed.children[0];
  journal.events.push(event(8,{kind:'decision',accepted:false,action:'navigate',reason:'handset_down'}));
  await refresh();
  assert.equal(feed.scrollTop,0,'New events must not pull a reader away from older rows');
  assert.equal(feed.children[0],readingRow,'Appending immutable events preserves the rows being read');
  assert.equal(get('operator-journal-latest').hidden,false);
  get('operator-journal-latest').listeners.click();
  assert.equal(feed.scrollTop,feed.scrollHeight-feed.clientHeight);
  assert.equal(feed.focused,true,'The log receives keyboard focus after the jump button is hidden');
  assert.equal(get('operator-journal-latest').hidden,true);

  journal.error={code:'file_unavailable',message:'Не удалось записать журнал в локальный файл.'};journal.unsaved=true;
  await refresh();
  assert.equal(feed.children.length,8,'File write failures must retain the RAM events');
  assert.equal(get('operator-journal-error').hidden,false);
  assert.match(text(get('operator-journal-error')),/Не удалось записать/);
  assert.match(text(get('operator-journal-status')),/памят|не.*записан/i);

  journal={mode:'session',visit_id:'synthetic-visit-a',events:[
    event(1,{kind:'error',code:'audio_too_long',stage:'vad',reaction:'retry_input'}),
    event(2,{kind:'error',code:'audio_failed',stage:'playback',reaction:'canonical_recovery'}),
    event(3,{kind:'error',code:'provider_or_validation_failure',stage:'dialogue_response',reaction:'safe_fallback'}),
    event(4,{kind:'error',code:hostile,stage:'unknown_stage',reaction:'unknown_reaction'}),
    event(5,{kind:'playback',state:'queued',response_id:'reply_a'}),
    event(6,{kind:'playback',state:'dispatch_started',response_id:'reply_a'}),
  ],error:null,unsaved:false};
  await refresh();
  assert.match(text(feed.children[0]),/Речевой фрагмент слишком длинный/);
  assert.match(text(feed.children[0]),/Выделение речи/);
  assert.match(text(feed.children[0]),/Ожидается повторный ввод/);
  assert.match(text(feed.children[0]),/audio_too_long/,'Technical error code remains available');
  assert.match(text(feed.children[1]),/Воспроизведение звука/);
  assert.match(text(feed.children[1]),/Восстановление по правилам текущего сценария/);
  assert.match(text(feed.children[2]),/Подготовка ответа Мишки/);
  assert.match(text(feed.children[2]),/Безопасный резервный ответ/);
  assert.match(text(feed.children[3]),/причина не уточнена/);
  assert.match(text(feed.children[3]),/Этап не определён/);
  assert.match(text(feed.children[3]),/Реакция не уточнена/);
  assert(text(feed.children[3]).includes(hostile),'Unknown codes also remain literal text, never HTML');
  assert.match(text(feed.children[4]),/Воспроизведение в очереди/);
  assert.match(text(feed.children[5]),/Начата передача звука/);
  assert(!text(feed.children[4]).includes('Воспроизведение началось'));
  assert(!text(feed.children[5]).includes('Воспроизведение началось'),'Dispatch start is not a native playback acknowledgement');


  // Operator projection is fed by the real authorized DOM bridge, not fabricated UI bubbles.
  const {projectDialog}=await import('../web/clinic/src/JournalProjection.mjs');
  const readProjection=()=>projectDialog(feed.children.map(el=>el._clinic).filter(Boolean));
  const synthetic=(sequence,data)=>({sequence,at,...data});
  const rows=[
    {kind:'output',source:'operator',state:'planned',response_id:'first',text:'Synthetic operator line'},
    {kind:'output',source:'recorded',state:'planned',response_id:'second',text:'Synthetic recording'},
    {kind:'playback',state:'dispatch_started',response_id:'first'},
    {kind:'playback',state:'completed',response_id:'second'},
    {kind:'playback',state:'cancelled',response_id:'first'},
    {kind:'playback',state:'started',response_id:'first'}, // stale receipt after cancellation
    {kind:'playback',state:'failed',response_id:'no-known-plan'},
    {kind:'output',source:'dialogue',state:'planned',response_id:'redacted',label:'Личная реплика: текст не сохраняется'},
    {kind:'playback',state:'completed',response_id:'redacted'},
    {kind:'input',source:'voice',recognized:false},
    {kind:'input',source:'voice',recognized:true,text:'Ответ о возрасте скрыт',label:'Распознан ответ на вопрос о возрасте'},
    {kind:'game',phase:'question',game_id:'free_lights',question:'Synthetic silent cues'},
    {kind:'game',phase:'answer',game_id:'free_lights',answer:'7'},
    {kind:'input',source:'button',button_id:7,edge:'released'},
    {kind:'decision',action:'ButtonReleased',accepted:false,reason:'button_edge_ack'},
    {kind:'decision',action:'ButtonReleased',accepted:false,reason:'unknown_rejection'},
    {kind:'game',phase:'result',game_id:'free_lights',result:'correct'},
    {kind:'input',source:'voice',recognized:true,text:'Synthetic actual speech'},
  ];
  journal={mode:'session',visit_id:'synthetic-view-proof',events:rows.map((r,i)=>synthetic(i+1,r)),error:null,unsaved:false};
  await refresh();
  let projected=readProjection(),bySeq=new Map(projected.map(r=>[r.seq,r]));
  assert.equal(feed.children.length,rows.length,'Complete journal is not filtered');
  assert.match(text(feed.children[0]),/Источник.*Оператор голосом Мишки/);
  assert.deepEqual(projected.filter(r=>r.actor!=='device').map(r=>r.seq),[1,2,18]);
  assert.equal(bySeq.get(1).operator,true);assert.equal(bySeq.get(2).operator,false);
  assert.equal(bySeq.get(1).state,'Воспроизведение отменено');
  assert.equal(bySeq.get(2).state,'Воспроизведение завершилось');
  assert.equal(feed.children[0]._clinic.phase,'planned','Projection must not mutate source snapshots');
  assert.equal(bySeq.get(7).actor,'device');assert.equal(bySeq.get(7).x,'Ошибка воспроизведения');
  assert.equal(bySeq.get(8).actor,'device');assert.equal(bySeq.get(8).detail,true);assert.equal(bySeq.get(8).state,'Воспроизведение завершилось');assert.equal(bySeq.get(8).x,'Личная реплика: текст не сохраняется');
  assert.equal(bySeq.get(10).actor,'device');assert.equal(bySeq.get(11).x,'Ответ о возрасте скрыт');
  assert.equal(bySeq.get(12).actor,'device');assert.equal(bySeq.get(13).actor,'device');
  assert.equal(bySeq.get(14).keyId,7);assert.equal(bySeq.has(15),false);assert.equal(bySeq.has(16),true);
  assert.equal(bySeq.get(17).state,'Верно');
  assert.equal(bySeq.get(18).actor,'child');
  journal={...journal,visit_id:'synthetic-disjoint-visit',events:[
    synthetic(1,{kind:'playback',state:'completed',response_id:'first'}),
    synthetic(2,{kind:'output',state:'planned',source:'recorded',response_id:'first',text:'A new plan'}),
    synthetic(3,{kind:'playback',state:'dispatch_started',response_id:'first'})]};
  await refresh();projected=readProjection();
  assert.deepEqual(projected.map(r=>[r.seq,r.phase]),[[1,'completed'],[2,'dispatch_started']]);
  assert.equal(projected[1].state,'Начата передача звука на воспроизведение','Dispatch is not hearing or even playback start');
  journal.events.push(synthetic(4,{kind:'output',source:'recorded',response_id:'first',state:'planned',text:'An ambiguous legacy plan'}));
  await refresh();assert.deepEqual(readProjection().map(r=>r.seq),[1,2,3,4],'Reused IDs must not bind cross-plan');
  // One minute of silence returns to the menu. A raw or rejected timer
  // is never a session-end receipt; only the second committed timeout closes it.
  journal={...journal,visit_id:'synthetic-two-stage-idle',events:[
    synthetic(1,{kind:'decision',action:'InteractionIdleExpired',accepted:true,reason:'dialogue_idle_menu',label:'Возврат в главное меню после минуты тишины'}),
    synthetic(2,{kind:'decision',action:'InteractionIdleExpired',accepted:false,reason:'interaction_idle_safety_preserved'}),
    synthetic(3,{kind:'decision',action:'InteractionIdleExpired',accepted:true,reason:'interaction_idle'}),
    synthetic(4,{kind:'lifecycle',state:'ended'}),
  ]};await refresh();
  assert.equal(readProjection().find(r=>r.seq===1).x,'Возврат в главное меню после минуты тишины');
  assert.match(text(feed.children[0]),/Таймер бездействия/);assert.doesNotMatch(text(feed.children[0]),/заверш[её]н/i);
  assert.doesNotMatch(text(feed.children[1]),/заверш[её]н/i);assert.match(text(feed.children[2]),/Сеанс завершён по бездействию/);
  assert.deepEqual(readProjection().filter(r=>r.seq>=3).map(r=>r.seq),[4],'One session-end event in the dialogue, not two');

  journal={...journal,visit_id:'synthetic-empty',events:[]};await refresh();
  assert.deepEqual(readProjection(),[],'An empty or changed visit carries no old replies');

  journal={mode:'session',visit_id:'synthetic-visit-b',events:[event(1,{kind:'lifecycle',state:'started',label:'Новый синтетический визит'})],error:null,unsaved:false};
  await refresh();
  assert.equal(feed.children.length,1);
  assert(!text(feed).includes(hostile),'A new visit cannot merge old private text');
  assert.equal(get('operator-journal-error').hidden,true);
  journal.events=[];await refresh();
  assert.equal(feed.children.length,0);
  assert.equal(get('operator-journal-empty').hidden,false);

  journal={mode:'off',events:[event(1,{text:hostile})],error:null};await refresh();
  assert.equal(get('operator-journal-content').hidden,true);
  assert(!text(feed).includes(hostile),'Off must ignore and clear even unexpected returned events');

  journal={mode:'session',events:[event(1,{text:hostile})],error:null};await refresh();
  journalStatus=401;await refresh();
  assert.equal(feed.children.length,0,'Lost authorization clears private rows');
  assert.match(text(get('operator-journal-error')),/Нет доступа/);
  journalStatus=503;await refresh();
  assert.match(text(get('operator-journal-error')),/не настроен/);
  journalStatus=200;journalReject=true;await refresh();
  assert.match(text(get('operator-journal-error')),/Не удалось/);
  assert(!text(get('operator-journal-error')).includes('SYNTHETIC_PRIVATE_INTERNAL_FAILURE'));
  journalReject=false;journal={mode:'session',events:[event(-1)],error:null};await refresh();
  assert.equal(feed.children.length,0);
  assert.equal(get('operator-journal-error').hidden,false);
  assert(requests.every(({url,options})=>url.startsWith('/stand/operator')&&options.credentials==='same-origin'&&options.cache==='no-store'&&!options.method));
  windowListeners.pagehide();
  console.log('operator session journal: off/session/file, ASR provenance, playback phases, game details, literal text, reader scroll, file failure retention, visit replacement, auth/network/schema failures passed');
}
main().catch(error=>{console.error(error);process.exitCode=1;});
