'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
class Element{
 constructor(){this.children=[];this.dataset={};this.hidden=false;this.listeners={};this.value='all';this._text='';this._scroll=0;this.clientHeight=180;this.classList={add(){},remove(){}};}
 set textContent(value){this._text=String(value);this.children=[];}
 get textContent(){return this._text;}
 set innerHTML(_){throw Error('Never interpret journal HTML');}
 append(...nodes){this.children.push(...nodes);}
 replaceChildren(...nodes){this.children=nodes;this._text='';}
 addEventListener(name,fn){this.listeners[name]=fn;}
 setAttribute(){}
 focus(){}
 get scrollHeight(){return Math.max(this.clientHeight,this.children.length*90);}
 get scrollTop(){return this._scroll;}
 set scrollTop(value){this._scroll=Math.max(0,Math.min(value,this.scrollHeight-this.clientHeight));}
}
const text=node=>typeof node==='string'?node:node.textContent+' '+node.children.map(text).join(' ');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const at='2026-12-25T05:00:00+00:00';
const decision=(sequence,reason,extra={})=>({sequence,at,kind:'decision',action:'SpeechReceived',reason,accepted:true,from_mode:'exhibition_name_capture',to_mode:'exhibition_name_capture',...extra});
const input=(sequence,voice,confidence)=>({sequence,at,kind:'input',source:'voice',recognized:true,text:voice,confidence});
let checks=0;const eq=(a,b,m)=>{checks++;assert.equal(a,b,m)},ok=(a,m)=>{checks++;assert.ok(a,m)};
async function main(edition){
 const elements=new Map(),requests=[],get=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id)};
 let journal={mode:'session',visit_id:'synthetic',events:[],error:null,unsaved:false};
 const doc={hidden:false,documentElement:{lang:'ru'},getElementById:get,createElement:()=>new Element(),addEventListener(){}};
 const monitor={sampled_at:1700000005,stream:'monitor-a',cursor:1,gap:false,items:[{cursor:1,at:1700000000,kind:'started',data:{}}],health:{},mode:'idle',alert:null};
 const context=vm.createContext({document:doc,window:{addEventListener(){}},Date,URLSearchParams,AbortController,setTimeout:()=>1,clearTimeout(){},fetch:async(url,options)=>{
   requests.push({url,options});ok(options.credentials==='same-origin'&&options.cache==='no-store');
   if(url==='/stand/operator/session-journal')return{ok:true,status:200,json:async()=>structuredClone(journal)};
   ok(url.startsWith('/stand/operator?'),'Only existing authorized reads');
   return{ok:true,status:200,json:async()=>structuredClone(monitor)};
 },WebSocket:class{constructor(){throw Error('No websocket');}},localStorage:new Proxy({},{get(){throw Error('No private data in localStorage');}}),sessionStorage:new Proxy({},{get(){throw Error('No journal in sessionStorage');}})});
 vm.runInContext(fs.readFileSync('app/foundation/console/'+(edition==='classic'?'classic/':'')+'operator.js','utf8'),context);
 const refresh=async()=>{await get('operator-refresh').listeners.click();await flush()};
 await flush();const feed=get('operator-journal-feed');
 const row=seq=>feed.children[journal.events.findIndex(e=>e.sequence===seq)];
 const title=(seq,expected)=>{ok(text(row(seq)).includes(expected),edition+' '+seq+' '+expected);if(edition==='new')eq(row(seq)._clinic?.x,expected);eq(row(seq).dataset.category,'speech')};
 // Real observed shape from synthetic actual ASR→canonical journal gate:
 // even 0.99 ASR confidence + accepted handler did NOT commit the name.
 journal.events=[input(1,'Меня зовут Рома',.99),decision(2,'exhibition_name_unrecognized'),
   input(3,'Кажется, Рома',.99),decision(4,'exhibition_name_confirmation_started'),
   input(5,'Меня зовут',.99),decision(6,'exhibition_name_fragment_clarification'),
   input(7,'Да',.99),decision(8,'exhibition_age_question_started',{to_mode:'exhibition_age_prompt'}),
   decision(9,'irrelevant_accepted'),decision(10,'exhibition_name_confirmation_unrecognized'),
   decision(11,'exhibition_name_correction_requested'),
   decision(12,'input_retry',{accepted:false,code:'stt_low_confidence'}),
   decision(13,'exhibition_name_unrecognized',{accepted:false})];
 await refresh();
 title(2,'Имя не определено');title(4,'Имя требует подтверждения');title(6,'Нужно уточнить имя');
 title(10,'Ответ на подтверждение имени не определён');title(11,'Имя не подтверждено; нужен повтор');title(12,'ASR: недостаточная уверенность');
 ok(!text(row(8)).includes('Имя принято'),'Age transition without receipt cannot assert name');
 ok(!text(row(13)).includes('Имя не определено'),'Uncommitted engine outcome not asserted');
 if(edition==='new'){eq(row(8)._clinic,undefined);eq(row(9)._clinic,undefined)}
 // Wrong visit, malformed name, rejected/other reason and absent receipt cannot promote a transcript.
 for(const a of [
  {visit_id:'previous',changes:[{after:8,name:'Рома',input:1,literal:'Рома'}]},
  {visit_id:'synthetic',changes:[{after:8,name:'<img>'}]},
  {visit_id:'synthetic',changes:[{after:9,name:'Рома'}]},
  {visit_id:'synthetic',changes:[{after:13,name:'Рома'}]},
 ]){journal.addressing=a;await refresh();ok(!text(feed).includes('Имя принято'))}
 // A later validated receipt must update an already-rendered decision even
 // when the event list is byte identical. Do not copy the candidate value.
 journal.addressing={visit_id:'synthetic',changes:[{after:8,name:'Рома',input:3,literal:'Рома'}]};
 await refresh();title(8,'Имя принято');ok(!text(row(8)).includes('Рома'),'no new name text on decision row');
 journal.events.push(decision(14,'exhibition_name_corrected'));
 journal.addressing.changes.push({after:14,name:'Саша'});await refresh();title(14,'Имя изменено');
 // Locale changes refresh the same fixed labels, not recorded words or reason codes.
 doc.documentElement.lang='en';await refresh();title(2,'Name could not be determined');title(4,'Name needs confirmation');title(8,'Name accepted');
 doc.documentElement.lang='zh';await refresh();title(2,'未能确定姓名');title(4,'需要确认姓名');title(8,'姓名已接受');
 ok(text(row(1)).includes('Меня зовут Рома'),'original ASR preserved');
 journal={mode:'session',visit_id:'fresh',events:[input(1,'Привет',.99),decision(2,'exhibition_age_question_started')],error:null,unsaved:false};
 doc.documentElement.lang='ru';await refresh();ok(!text(feed).includes('Имя принято'),'new visit clears old receipt');
}
(async()=>{for(const edition of ['new','classic'])await main(edition);console.log('PASS',checks,'actual operator JS name outcome/receipt/privacy/locale checks across both editions')})().catch(err=>{console.error(err);process.exitCode=1});
