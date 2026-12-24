'use strict';
// Run with node; pure fixture, no network/device. Execute the actual console
// functions against a small DOM double rather than another implementation.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
function exercise(root){
const source=fs.readFileSync(root+'/console.js','utf8');
const fields={};
const node=tag=>({tag,children:[],className:'',_text:'',
 set textContent(value){this._text=String(value);this.children=[]},
 get textContent(){return this._text},
 append(...children){this.children.push(...children)}
});
let constructions=0;
const DateTimeFormat=new Proxy(Intl.DateTimeFormat,{construct(target,args){constructions++;return Reflect.construct(target,args)}});
const get=id=>(fields[id]||=(node('div')));
const doc={documentElement:{lang:'ru'},createElement:node};
const ctx=vm.createContext({console,Date,Intl:{DateTimeFormat},document:doc,$:get,
 liveSessionId:'fixture',liveClientEntries:[],liveResponseIds:new Set(),pendingTextInputs:[]});
const begin=source.indexOf('function recordLiveInput(');
const end=source.indexOf('function showError(',begin);
assert.ok(begin>=0&&end>begin);
vm.runInContext(source.slice(begin,end),ctx);
const base=Date.parse('2026-12-24T10:00:00Z');
assert.equal(ctx.liveTime(base/1000),ctx.liveTime(base),'seconds and milliseconds describe the same instant');
assert.equal(ctx.liveTime(base),'13:00:00');
for(const invalid of [undefined,null,NaN,Infinity,-1,0,'invalid','1798106400000'])
 assert.equal(ctx.liveTime(invalid),'—','missing time must not masquerade as current time');
ctx.liveClientEntries=[
 {title:'LOCAL INPUT',text:'redacted input',at:base},
 {title:'LOCAL ACK',text:'redacted acknowledgement',at:base+1300},
];
const state={session:{session_id:'fixture',state:'ACTIVE'},latencies:[],results:[
 {at:(base+700)/1000,result:{outputs:[{action:'s2s_text'}]}},
 {at:null,result:{outputs:[{action:'audio_retry'}]}},
],events:[{timestamp:(base+1600)/1000,sequence:1,type:'SessionEnded'}],
 pipeline_metrics:{events:[
 {event:'audio_ready',at:(base-1000)/1000}, // previous turn: must not count for this TTFA
 {event:'speech_end',at:(base+100)/1000},
 {event:'token_received',at:base+200},
 {event:'audio_ready',at:base+950},
 ]}};
ctx.renderLiveDialogue(state);
const rows=()=>get('live-dialogue-feed').children;
assert.deepEqual(rows().map(row=>row.children[0].textContent),[
 'AUDIO','LOCAL INPUT','INPUT','TOKEN','МИШКА / LLM','AUDIO','LOCAL ACK','SESSION','AUDIO'
]);
assert.deepEqual(rows().map(row=>row.children[2].dateTime||null),[
 new Date(base-1000).toISOString(), new Date(base).toISOString(),
 new Date(base+100).toISOString(), new Date(base+200).toISOString(),
 new Date(base+700).toISOString(), new Date(base+950).toISOString(),
 new Date(base+1300).toISOString(), new Date(base+1600).toISOString(), null
]);
assert.equal(rows().at(-1).children[2].textContent,'—');
assert.equal(get('live-ttfa').textContent,'TTFA 850 ms');
// No input marker: token is the start, not an earlier unrelated audio.
ctx.updateLiveMetrics({...state,pipeline_metrics:{events:[
 {event:'audio_ready',at:(base-200)/1000},{event:'token_received',at:(base+100)/1000},{event:'audio_ready',at:base+350}
]}});
assert.equal(get('live-ttfa').textContent,'TTFA 250 ms');
ctx.updateLiveMetrics({...state,pipeline_metrics:{events:[
 {event:'speech_end',at:base},{event:'audio_ready',at:(base-200)/1000}
]}});
assert.equal(get('live-ttfa').textContent,'TTFA ready');
const before=constructions;
const beforeLocal=JSON.stringify(ctx.liveClientEntries);
for(let i=0;i<8;i++)ctx.renderLiveDialogue(state);
assert.equal(constructions,before,'unchanged language must reuse formatter on every status refresh');
assert.equal(JSON.stringify(ctx.liveClientEntries),beforeLocal,'rendering must not mutate local history');
for(const lang of ['en','zh','ru']){
 doc.documentElement.lang=lang;
 ctx.renderLiveDialogue(state);
 assert.equal(rows()[1].children[2].textContent,new Intl.DateTimeFormat(lang,{timeZone:'Europe/Moscow',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).format(base));
}
assert.ok(constructions<=3,'formatter cache bounded by supported interface languages');
// Existing local acknowledgement and duplicate backend response must remain
// deduplicated when their normalized timestamps use different units. Also
// retain stable order at equal timestamps and scrub old-visit event history.
ctx.liveResponseIds.add('local-correlation');
const history={...state,results:[...state.results,
 {at:(base+1300)/1000,result:{outputs:[{action:'audio_retry'}]}},
 {at:base+9999,result:{correlation_id:'local-correlation',outputs:[{action:'s2s_text'}]}},
],events:[
 {session_id:'fixture',type:'SessionEnded',sequence:1,timestamp:base-9999},
 {session_id:'other',type:'SessionEnded',sequence:99,timestamp:base+9998},
 {session_id:'fixture',type:'SessionStarted',sequence:2,timestamp:(base-500)/1000},
 {session_id:'fixture',type:'SessionEnded',sequence:3,timestamp:base+1600},
]};
ctx.renderLiveDialogue(history);
const times=rows().map(row=>row.children[2].dateTime||null);
for(const discarded of [-9999,9998,9999]) assert(!times.includes(new Date(base+discarded).toISOString()));
const tied=rows().filter(row=>row.children[2].dateTime===new Date(base+1300).toISOString());
assert.deepEqual(tied.map(row=>row.children[0].textContent),['LOCAL ACK','AUDIO']);
assert.equal(rows().at(-1).children[2].textContent,'—');
assert.equal(JSON.stringify(ctx.liveClientEntries),beforeLocal);
ctx.renderLiveDialogue({...history,session:{session_id:'new-visit',state:'ACTIVE'},results:[],events:[],pipeline_metrics:{events:[]}});
assert.equal(ctx.liveClientEntries.length,0);assert.equal(ctx.liveResponseIds.size,0);
console.log(root,'PASS: diagnostic timestamp units, ordering, real dateTime, missing timestamps, TTFA, bounded formatter cache and duplicate/history fences');
}
for(const root of process.argv[2]?[process.argv[2]]:['app/foundation/console','app/foundation/console/classic']) exercise(root);
