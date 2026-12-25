'use strict';
const vm=require('node:vm'),assert=require('node:assert/strict'),fs=require('node:fs');
const original=fs.readFileSync('app/foundation/console/operator.js','utf8');
// Fixed sanitized operator-response fixtures. The ASGI check is separate.
const mk=(stream,cursor,mode,alert=null,items=[])=>({
 stream,cursor,mode,alert,items,gap:false,sampled_at:1700000000,health:{handset:'up',runtime:'READY'},
 non_critical_alert:null,alerts:alert?[alert]:[],
});
const item=(cursor,kind,type,episode)=>({cursor,kind,episode,at:1700000000+cursor/1000,data:{kind:type}});
const urgent={kind:'urgent_safety',episode:2,delivery_confirmed:false,adult_acknowledged:false};
const help={kind:'help_button',episode:2,delivery_confirmed:false,adult_acknowledged:false};
const full={
 base:mk('slow-case',1,'menu_ready'),
 urgent:mk('slow-case',2,'safety_stop',urgent,[item(2,'alert_opened','urgent_safety',2)]),
 normal:mk('hidden-case',1,'menu_ready'),
 open:mk('hidden-case',2,'wellbeing_check',help,[item(2,'alert_opened','help_button',2)]),
 closed:mk('hidden-case',3,'session_closed',null,[item(2,'alert_opened','help_button',2),item(3,'alert_ended','help_button',2)]),
};
const data={full,status:Object.fromEntries(Object.entries(full).map(([k,v])=>[k,{...v,items:[]}])),
 journal:{mode:'session',visit_id:'fixture',events:[],error:null,unsaved:false}};
const defer=()=>new Promise(resolve=>setImmediate(resolve));
class Clock {
 constructor(){this.at=0;this.n=0;this.tasks=new Map();}
 set=(f,ms=0)=>{const id=++this.n;this.tasks.set(id,{at:this.at+ms,f});return id;};
 clear=id=>{this.tasks.delete(id);};
 async until(t){for(;;){const next=[...this.tasks.entries()].filter(([,e])=>e.at<=t).sort((a,b)=>a[1].at-b[1].at||a[0]-b[0])[0];if(!next)break;
  this.at=next[1].at;this.clear(next[0]);next[1].f();await defer();}
  this.at=t;await defer();
 }
}
class Element {
 constructor(id,onText){this.id=id;this.onText=onText;this.children=[];this.dataset={};this.hidden=false;this.value='all';this.listeners={};this._text='';this.scrollTop=0;this.clientHeight=200;this.scrollHeight=200;this.classList={add(){},remove(){}};}
 get textContent(){return this._text;}
 set textContent(t){this._text=String(t);this.children=[];this.onText(this.id,this._text);}
 append(...nodes){this.children.push(...nodes);}
 replaceChildren(...nodes){this.children=nodes;this._text='';}
 addEventListener(name,fn){this.listeners[name]=fn;}
 focus(){}
}
function replay(role,journalMS,kind='urgent',code=original,override=null){
 const clock=new Clock(), requests=[], paints=[], els=new Map(), pageEvents={}, winEvents={};
 const onText=(id,t)=>{if(id==='operator-alert-title')paints.push({at:clock.at,t});};
 const get=id=>{if(!els.has(id))els.set(id,new Element(id,onText));return els.get(id);};
 const html=fs.readFileSync('app/foundation/console/operator.html','utf8');
 for(const m of html.matchAll(/\bid="([^"]+)"/g))get(m[1]);
 const document={hidden:false,body:{dataset:role==='status'?{operatorView:'status'}:{}},
  getElementById:id=>els.get(id)??null, createElement:()=>new Element('',onText),
  querySelectorAll:()=>[], addEventListener:(k,v)=>pageEvents[k]=v};
 const window={addEventListener:(k,v)=>winEvents[k]=v};
 const load=(ms,value,signal,code=200,ignoreAbort=false,waitSupport=null)=>new Promise((resolve,reject)=>{
  const error=()=>Object.assign(new Error('aborted'),{name:'AbortError'});
  if(signal.aborted){reject(error());return;}
  let id=null;
  const abort=()=>{if(id!==null)clock.clear(id);reject(error());};
  if(!ignoreAbort)signal.addEventListener('abort',abort,{once:true});
  if(Number.isFinite(ms))id=clock.set(()=>{signal.removeEventListener('abort',abort);resolve({ok:code>=200&&code<300,status:code,headers:{get:k=>k==='X-Operator-Wait'?waitSupport:null},json:async()=>structuredClone(value)});},ms);
 });
 const call=async(raw,opt)=>{
  const url=new URL(raw,'http://synthetic.invalid');
  assert.equal(url.origin,'http://synthetic.invalid');assert.equal(opt.method,undefined);
  assert.equal(opt.credentials,'same-origin');assert.equal(opt.cache,'no-store');
  requests.push({at:clock.at,path:url.pathname,hidden:document.hidden,signal:opt.signal,wait:url.searchParams.get('wait_ms'),revision:url.searchParams.get('observation_revision')});
  const seq=requests.filter(r=>r.path===url.pathname).length;
  const respond=(delay,sample)=>{
    const o=override?.({path:url.pathname,seq,at:clock.at,sample})||{};
    return load(o.delay??delay,o.value??sample,opt.signal,o.status??200,o.ignoreAbort??false,o.waitSupport??null);
  };
  if(url.pathname==='/stand/operator/session-journal')return respond(journalMS,data.journal);
  assert.equal(url.pathname,'/stand/operator');
  const key=kind==='urgent'?(clock.at>=300?'urgent':'base'):(clock.at>=600?'closed':clock.at>=400?'open':'normal');
  const value=structuredClone(data[role][key]);const after=Number(url.searchParams.get('after')||0);
  assert([null,'',value.stream].includes(url.searchParams.get('stream')));
  value.items=value.items.filter(x=>x.cursor>after);
  value.sampled_at=1700000000+clock.at/1000;
  return respond(25,value);
 };
 vm.runInContext(code,vm.createContext({document,window,Date,URLSearchParams,AbortController,
  setTimeout:clock.set,clearTimeout:clock.clear,fetch:call,WebSocket:class{constructor(){throw Error('no network');}}}));
 return {clock,requests,paints,get,visibility(value){document.hidden=value;pageEvents.visibilitychange();},
  status(){return requests.filter(x=>x.path==='/stand/operator').map(x=>x.at);},
  journal(){return requests.filter(x=>x.path==='/stand/operator/session-journal');},
  page(event){winEvents[event]();},alert(){return get('operator-alert').dataset;}, timeline(){return flat(get('operator-timeline'));}};
}
const flat=e=>[e.textContent,...e.children.map(flat)].join(' ');
async function matrix(code){
 for(const [role,ms] of [['full',25],['full',3000],['full',Infinity],['status',Infinity]]){
  const f=replay(role,ms,'urgent',code);
  await f.clock.until(299);
  assert.equal(f.alert().active,'false');
  assert.equal(f.get('operator-connection').textContent,'На связи');
  const when=1050;
  await f.clock.until(when-1);
  assert.equal(f.alert().active,'false');
  assert.equal(f.get('operator-connection').textContent,'На связи','the old success still looks current');
  await f.clock.until(when);
  assert.equal(f.alert().active,'true');
  assert.equal(f.alert().level,'urgent');
  assert.equal(f.alert().stale,'false');
  assert.equal(f.paints.find(x=>x.t.includes('Подойдите')).at,when);
  assert.equal(f.journal().length===0,role==='status');
  console.log(JSON.stringify({role,journal_ms:Number.isFinite(ms)?ms:'hangs',request_ms:f.status().slice(0,2),urgent_committed_ms:300,dom_urgent_ms:when,lag_from_commit_ms:when-300}));
 }
 for(const role of ['full','status']){
  const f=replay(role,Infinity,'hidden',code);
  await f.clock.until(100);f.visibility(true);
  await f.clock.until(2200);
  assert(f.requests.every(r=>!r.hidden),'no fetch while hidden');
  assert.deepEqual(f.status(),[0]);
  const inflight=f.journal().find(r=>r.at===0);
  if(inflight)assert.equal(inflight.signal.aborted,true);
  f.visibility(false);
  await f.clock.until(2225);
  assert.equal(f.alert().active,'false');
  assert.equal(f.alert().stale,'false');
  assert(f.paints.every(x=>!x.t.includes('Ребёнок нажал помощь')&&!x.t.includes('Подойдите')));
  const timeline=f.timeline();
  assert.equal(/Ребёнок нажал помощь/.test(timeline),role==='full');
  assert.equal(/Предварительный сигнал снят/.test(timeline),role==='full');
  console.log(JSON.stringify({role,visibility:'hidden open/close -> visible',activity_between_ms:[400,600],request_ms:f.status(),active:f.alert().active,stale:f.alert().stale,history:/Предварительный сигнал снят/.test(timeline)}));
 }
}

const liveJournal=id=>({mode:'session',visit_id:id,events:[{sequence:1,kind:'input',at:'2026-12-17T00:00:00Z',
 source:'voice',recognized:true,text:id}],error:null,unsaved:false});
async function lifecycle(code){
 for(const oldStatus of [200,401]){
   const fake=replay('full',25,'urgent',code,({path,seq,sample})=>{
     if(path.endsWith('session-journal'))return seq===1?{delay:400,ignoreAbort:true,status:oldStatus,value:liveJournal('STALE_PRIVATE_JOURNAL')}:{value:liveJournal('FRESH_JOURNAL')};
     return seq===1?{delay:500,ignoreAbort:true,status:oldStatus}:{value:structuredClone(data.full.urgent)};
   });
   await fake.clock.until(100);fake.visibility(true);
   assert(fake.requests.slice(0,2).every(r=>r.signal.aborted),'hide independently aborts both current reads');
   await fake.clock.until(110);fake.visibility(false);
   await fake.clock.until(135);
   assert.equal(fake.alert().level,'urgent');
   assert.match(flat(fake.get('operator-journal-feed')),/FRESH_JOURNAL/);
   await fake.clock.until(1100);
   assert.equal(fake.alert().level,'urgent','late successful status cannot replace new status with idle');
   assert.equal(fake.alert().stale,'false','late 401 cannot mark a newer snapshot offline');
   assert.match(flat(fake.get('operator-journal-feed')),/FRESH_JOURNAL/);
   assert(!flat(fake.get('operator-journal-feed')).includes('STALE_PRIVATE_JOURNAL'));
   assert.deepEqual(fake.status(),[0,110],'only current owner can schedule polls');
   await fake.clock.until(1135);
   assert.deepEqual(fake.status(),[0,110,1135]);
   fake.page('pagehide');await fake.clock.until(1535);
   assert.deepEqual(fake.status(),[0,110,1135],'cached navigation schedules no new poll');
   assert(!flat(fake.get('operator-journal-feed')).includes('FRESH_JOURNAL'));
   fake.page('pageshow');await fake.clock.until(1560);
   assert.deepEqual(fake.status(),[0,110,1135,1535]);
 }
 const deniedJournal=replay('full',25,'urgent',code,({path,seq})=>path.endsWith('session-journal')
    ?(seq===1?{value:liveJournal('PRIVATE_BEFORE_401')}:{status:401}):{});
 await deniedJournal.clock.until(25);
 assert.match(flat(deniedJournal.get('operator-journal-feed')),/PRIVATE_BEFORE_401/);
 await deniedJournal.clock.until(1050);
 assert.equal(deniedJournal.alert().level,'urgent');
 assert.equal(deniedJournal.alert().stale,'false');
 assert.match(deniedJournal.get('operator-journal-error').textContent,/Нет доступа к журналу/);
 assert.equal(deniedJournal.get('operator-journal-feed').children.length,0);
 const deniedStatus=replay('full',25,'urgent',code,({path,seq})=>path.endsWith('session-journal')
    ?{value:liveJournal('JOURNAL_CONTINUES')} : seq===3?{status:401}:{});
 await deniedStatus.clock.until(2075);
 assert.equal(deniedStatus.alert().level,'urgent');assert.equal(deniedStatus.alert().stale,'true');
 assert.match(deniedStatus.get('operator-error').textContent,/Нет доступа/);
 assert.match(flat(deniedStatus.get('operator-journal-feed')),/JOURNAL_CONTINUES/);
 await deniedStatus.clock.until(3100);assert.equal(deniedStatus.alert().stale,'false');
 const delayedStatus=replay('full',25,'urgent',code,({path,seq})=>path.endsWith('session-journal')
    ?{value:liveJournal('JOURNAL_CONTINUES')} : seq===2?{delay:6500,ignoreAbort:true,value:data.full.base}:{});
 await delayedStatus.clock.until(6025);
 assert.equal(delayedStatus.alert().stale,'true');
 assert.match(flat(delayedStatus.get('operator-journal-feed')),/JOURNAL_CONTINUES/);
 await delayedStatus.clock.until(7050);
 assert.equal(delayedStatus.alert().stale,'false');assert.equal(delayedStatus.alert().level,'urgent');
 await delayedStatus.clock.until(7530);
 assert.equal(delayedStatus.alert().level,'urgent','old timed-out response cannot erase current alert');
 assert.deepEqual(delayedStatus.status(),[0,1025,7025],'timed-out status owner cannot add a timer');
 console.log('lifecycle: old status+private journal resolve/401 ignored, hide/resume and page cache, isolated 401/timeout and recovery passed');
}

async function negotiated(code){
 // The server-side wait itself is covered through the authenticated ASGI/API
 // and actual Chromium gate; this clock proves request-owner mechanics alone.
 const reply=(state,revision,waitSupport='1')=>({value:{...structuredClone(state),observation_revision:revision},waitSupport});
 const full=replay('full',Infinity,'urgent',code,({path,seq,sample})=>{
   if(path!=='/stand/operator')return {};
   if(seq===1)return reply(data.full.base,1);
   if(seq===2)return {...reply(data.full.urgent,2),delay:100};
   return reply(sample,2,'0');
 });
 await full.clock.until(324);assert.equal(full.alert().active,'false');
 assert.deepEqual(full.status(),[0,225]);
 const wait=full.requests.filter(r=>r.path==='/stand/operator')[1];assert.equal(wait.wait,'800');assert.equal(wait.revision,'1');
 await full.clock.until(325);assert.equal(full.alert().level,'urgent');
 assert.equal(full.paints.find(x=>x.t.includes('Подойдите')).at,325);
 await full.clock.until(1549);assert.deepEqual(full.status(),[0,225,525]);
 await full.clock.until(1550);assert.deepEqual(full.status(),[0,225,525,1550]);
 assert.equal(full.requests.filter(r=>r.path==='/stand/operator').at(-1).wait,null,'saturated or old server falls back');
 const hidden=replay('full',Infinity,'urgent',code,({path,seq,sample})=>{
   if(path!=='/stand/operator')return {};
   return seq===1?reply(data.full.base,1):seq===2?{...reply(data.full.base,1),delay:500,ignoreAbort:true}:reply(data.full.urgent,2);
 });
 await hidden.clock.until(250);hidden.visibility(true);
 const abandoned=hidden.requests.filter(r=>r.path==='/stand/operator').at(-1);assert.equal(abandoned.wait,'800');assert(abandoned.signal.aborted);
 await hidden.clock.until(400);hidden.visibility(false);
 await hidden.clock.until(425);assert.equal(hidden.alert().level,'urgent');assert.equal(hidden.requests.filter(r=>r.path==='/stand/operator').find(r=>r.at===400).wait,null,'resume must be immediate');
 await hidden.clock.until(725);assert.equal(hidden.alert().level,'urgent','late suspended wait must not clear current signal');
 const viewer=replay('status',Infinity,'urgent',code,({path,sample})=>path==='/stand/operator'?reply(sample,9):{});
 await viewer.clock.until(1100);assert.deepEqual(viewer.status(),[0,1025]);assert(viewer.requests.every(r=>r.wait===null&&r.revision===null));
 assert.equal(viewer.journal().length,0);
 console.log('negotiated actual UI owner: 25ms simulated post-commit, saturation fallback, hidden/resume/late-owner fence, viewer privacy');
}
(async()=>{await matrix(original);await lifecycle(original);await negotiated(original);await negotiated(fs.readFileSync('app/foundation/console/classic/operator.js','utf8'));})().catch(e=>{console.error(e);process.exitCode=1;});
