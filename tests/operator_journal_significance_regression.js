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

  const sample=(events)=>({mode:'session',visit_id:'synthetic-visit',events,error:null,unsaved:false});
  const speech=event(1,{source:'text',text:'Синтетическая реплика'});
  const decision=(sequence,action,reason,to_mode='wellbeing_check')=>({sequence,at,kind:'decision',action,reason,to_mode,accepted:true});
  const priority=[speech,decision(2,'SpeechReceived','dialogue_turn','bear_dialogue'),
    event(3,{source:'button',action:'ButtonPressed',button:5}),decision(4,'ButtonPressed','help_priority')];
  const defaults={
    1:sample([...priority,event(5,{source:'button',action:'ButtonPressed',button:1}),decision(6,'ButtonPressed','support_continue')]),
    7:sample([...priority,event(5,{source:'button',action:'ButtonPressed',button:7}),decision(6,'ButtonPressed','help_requested','safety_stop')]),
    0:sample([speech,decision(2,'SpeechReceived','urgent_safety','safety_stop')]),
    2:sample([speech,decision(2,'VoiceIntentReady','help_requested','safety_stop')])
  };
  const samples=process.argv.includes('--stdin')?JSON.parse(fs.readFileSync(0,'utf8')):defaults;
  const pending=structuredClone(samples[1]);
  pending.events=pending.events.slice(0,pending.events.findIndex(x=>x.reason==='help_priority')+1);
  const cases=[['pending',pending,0],['cancel',samples[1],0],['button',samples[7],0],['urgent',samples[0],1],['help',samples[2],1]];
  for(const [name,action,accepted,n] of [['rejected','VoiceIntentReady',false,0],['voice','VoiceIntentReady',true,1],['unrelated','ButtonPressed',true,0]]){
    cases.push([name,{...pending,visit_id:name,events:[event(1),event(2,{kind:'decision',action,accepted,reason:'urgent_safety',to_mode:'safety_stop'})]},n]);
  }
  const counts=[]; const feedText=e=>typeof e==='string'?e:e.textContent+' '+e.children.map(feedText).join(' ');
  for(const [name,sample,n] of cases){
    journal=sample;
    await refresh();
    const count=Number(get('operator-significant-count').textContent);
    console.log(name,count,text(get('operator-significant-list')).slice(0,160));
    counts.push(count);
    if(name==='button')assert.match(feedText(get('operator-journal-feed')),/help_requested/);
    if(name==='pending')assert.match(feedText(get('operator-journal-feed')),/help_priority/);
  }
  assert.deepEqual(counts,cases.map(c=>c[2]));
}
main().catch(error=>{console.error(error);process.exitCode=1;});
