'use strict';
const assert=require('assert'),fs=require('fs'),vm=require('vm');
const root=process.argv[2]||'app/foundation/console';
const source=fs.readFileSync(`${root}/console.js`,'utf8'),phone=fs.readFileSync(`${root}/phone.js`,'utf8');
// Reuse the existing actual console/phone VM fixture, without executing its suite.
const existing=fs.readFileSync('tests/console_phone_regression.js','utf8');
const fixtureContext={assert,vm,source,phone,console,Event};
vm.runInNewContext(existing.slice(existing.indexOf('function snapshotFences('),existing.indexOf('function serverInstanceRecovery(){'))+';this.fixture=snapshotFences;',fixtureContext);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function setup(){
 const {context,fields,snapshot}=fixtureContext.fixture(),requests=[];let unlock,unlocks=0;
 context.document.createElement=()=>({dataset:{},append(...nodes){this.children=nodes;},toggleAttribute(name,on){this[name]=on;}});
 const list=context.$('phone-choices');
 list.replaceChildren=(...children)=>{list.children=children;};
 Object.assign(context,{authBlocked:false,wsReloadRequired:false,wsSnapshotReady:true,current:null,recordLiveInput:()=>{},recordLiveResult:()=>{},AbortController,session:()=> 'stand'});
 context.unlockAudio=()=>{unlocks++;return new Promise(resolve=>unlock=resolve);};
 context.startMic=()=>{throw new Error('sound admission must not request a microphone');};
 context.fetchWithTimeout=(path,options)=>new Promise(resolve=>requests.push({path,body:JSON.parse(options.body),signal:options.signal,resolve}));
 vm.runInContext(source.slice(source.indexOf('const MAX_PENDING_POSTS ='),source.indexOf('function recordLiveInput(')),context);
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),context);
 vm.runInContext(phone.slice(phone.indexOf('function mountPhone')),context);
 let cursor=0;
 const state=({epoch=30,version=1,sid='stand',quiet=true,node='awaiting_handset',active=true,contextGeneration=0}={})=>{
  const value=snapshot(epoch,++cursor,false,version);value.session.state=active?'ACTIVE':'IDLE';value.session.node=node;
  Object.assign(value.simulator,{instance_id:'d'.repeat(16)});
  Object.assign(value.simulator.session,{session_id:sid,context_generation:contextGeneration,node,interaction_active:active,interaction_route:active?'panel':null,session_actions:active?(quiet?['end','enable_audio']:['end']):['start']});
  value.canonical_state={mode:node,interaction_active:active,silent_mode:quiet};value.simulator.microphone.eligible=!quiet;return value;
 };
 const show=options=>{const value=state(options);context.render(value);return value;};
 return {context,fields,requests,state,show,unlock:value=>unlock(value),unlocks:()=>unlocks};
}
async function explicitSound(){
 const h=setup(),attributes={};h.fields['phone-sound'].setAttribute=(key,value)=>{attributes[key]=value;};h.show();const button=h.fields['phone-sound'];
 assert.strictEqual(button.textContent,'Включить звук сеанса','running local audio is not runtime sound admission');
 assert.strictEqual(attributes['aria-pressed'],'false');assert.match(h.fields['phone-media-status'].textContent,/Тихий режим/);
 assert.match(h.fields['phone-instruction'].textContent,/Подними трубку.*продолжить.*нажми стрелочку/);
 assert.doesNotMatch(h.fields['phone-instruction'].textContent,/Включить звук/);
 const enabling=button.onclick({detail:0});assert.strictEqual(h.unlocks(),1);assert.strictEqual(h.requests.length,0);
 h.unlock({state:'running'});await tick();
 assert.deepStrictEqual(h.requests[0].body,{action:'enable_audio',instance_id:'d'.repeat(16),epoch:30,session_id:'stand',context_generation:0,state_version:1});
 assert.strictEqual(h.requests[0].path,'/stand/simulator/action');
 h.requests[0].resolve({state:h.state({quiet:false,version:2,node:'game_active'})});await enabling;
 assert.strictEqual(h.context.current.session.handset_up,false,'sound never manufactures a handset edge');
 assert.strictEqual(button.textContent,'Звук включён');assert.strictEqual(attributes['aria-pressed'],'true');
 const locked=setup();locked.show();const failed=locked.fields['phone-sound'].onclick({detail:0});locked.unlock({state:'suspended'});await failed;
 assert.strictEqual(locked.requests.length,0);assert.match(locked.fields['phone-error'].textContent,/Браузер не разрешил звук/);
}
async function staleUnlock(){
 for(const mutation of ['version','visit','epoch','context','socket','disconnect','end']){
  const h=setup();h.show();const enabling=h.fields['phone-sound'].onclick({detail:0});let ending;
  if(mutation==='version')h.show({version:2});
  if(mutation==='visit')h.show({sid:'next'});
  if(mutation==='epoch')h.show({epoch:31});
  if(mutation==='context')h.show({contextGeneration:1});
  if(mutation==='socket')h.context.ws={readyState:1};
  if(mutation==='disconnect')h.context.ws.readyState=3;
  if(mutation==='end'){ending=h.fields['phone-end'].onclick({detail:0});assert.strictEqual(h.requests[0].body.action,'end');}
  h.unlock({state:'running'});await enabling;
  assert.strictEqual(h.requests.filter(r=>r.body.action==='enable_audio').length,0,`${mutation} revokes a pending sound unlock`);
  if(ending){h.requests[0].resolve({state:h.state({epoch:31,active:false})});await ending;}
 }
 const h=setup();h.show();const enabling=h.fields['phone-sound'].onclick({detail:0});h.unlock({state:'running'});await tick();
 const ending=h.fields['phone-end'].onclick({detail:0});assert.strictEqual(h.requests[0].signal.aborted,true,'End aborts submitted sound grant');
 h.requests[1].resolve({state:h.state({epoch:31,active:false})});await ending;
 h.requests[0].resolve({state:h.state({quiet:false})});await enabling;
 assert.strictEqual(h.context.current.simulator.epoch,31,'late audio response cannot revive the ended visit');
}
function quietDayHint(){
 for(const node of ['schedule_weather','awaiting_handset']){
  const h=setup(),value=h.state({quiet:false,node,version:2});
  value.session.handset_up=true;value.simulator.devices.handset.state='up';
  value.simulator.prompt={text:'Подними трубку.'};
  if(node==='schedule_weather')value.canonical_state.pending_information_kind='date';
  value.canonical_state.ring_phase='finishing';
  h.context.render(value);
  assert.match(h.fields['phone-instruction'].textContent,/Звонок закончится/);
  assert.match(h.fields['phone-mode-badge'].textContent,/Звонок заканчивается/);
  assert.match(h.fields['phone-prompt'].textContent,/Трубка поднята/);
 }
 const h=setup(),value=h.state({node:'schedule_weather'});value.canonical_state.pending_information_kind='date';h.context.render(value);
 assert.match(h.fields['phone-instruction'].textContent,/Подними трубку.*выбранный вопрос.*нажми стрелочку/);
 assert.doesNotMatch(h.fields['phone-instruction'].textContent,/Включить звук/);
}
async function staleContextEnd(){
 const h=setup();h.show();const end=h.fields['phone-end'];end.onkeydown({code:'Enter',repeat:false});
 h.show({contextGeneration:1});await end.onclick({detail:0});
 assert.strictEqual(h.requests.length,0,'End captured before a fresh card cannot close the new child context');
 const currentEnd=end.onclick({detail:0});assert.strictEqual(h.requests[0].body.context_generation,1);
 h.requests[0].resolve({state:h.state({contextGeneration:1,active:false,epoch:31})});await currentEnd;
}
async function gestureAndQueue(){
 for(const mutation of ['version','visit','context','socket','cancel']){
  const h=setup();h.show();const button=h.fields['phone-sound'];button.onpointerdown({button:0});
  if(mutation==='context')h.show({contextGeneration:1});if(mutation==='version')h.show({version:2});if(mutation==='visit')h.show({sid:'next'});if(mutation==='socket')h.context.ws={readyState:1};if(mutation==='cancel')button.onpointercancel();
  await button.onclick({detail:1});assert.strictEqual(h.unlocks(),0,`${mutation} invalidates the captured media gesture`);assert.strictEqual(h.requests.length,0);
 }
 const h=setup();h.show();const held=h.context.post('/stand/text',{text:'synthetic queue blocker'});
 const enabling=h.fields['phone-sound'].onclick({detail:0});h.unlock({state:'running'});await tick();assert.strictEqual(h.requests.length,1);
 h.show({version:2});h.requests[0].resolve({});await held;await enabling;
 assert.strictEqual(h.requests.length,1,'actual FIFO revalidates exact state_version at dispatch');
 const global=setup();global.show();let pointerdown;global.context.window.addEventListener=(event,handler)=>{if(event==='pointerdown')pointerdown=handler;};
 vm.runInContext(source.split('\n').find(line=>line.startsWith("window.addEventListener('pointerdown'")),global.context);
 pointerdown();global.unlock({state:'running'});await tick();assert.strictEqual(global.requests.length,0,'global pointerdown unlock has no server sound grant');
 const local=setup();local.show({active:false});const onlyUnlock=local.fields['phone-sound'].onclick({detail:0});local.unlock({state:'running'});await onlyUnlock;
 assert.strictEqual(local.requests.length,0,'local media unlock without advertised action cannot enable a runtime session');
}
function physicalLighting(){
 const key={dataset:{},setAttribute(){}};const c=vm.createContext({Event,connected:()=>true,bridge:{media:()=>({inputReady:true})},stage:{dispatchEvent:e=>{assert.equal(e.type,'clinic-device');return true;}},keys:new Map([[2,key]]),channels:{2:[13,12]},state:{physical_lighting:{13:1,12:0}},simulator:null,model:null,input:{pressed:()=>new Set()},canMutate:()=>false});
 vm.runInContext(phone.slice(phone.indexOf('function renderMechanical('),phone.indexOf('function cleanup(')),c);c.renderMechanical();
 assert.strictEqual(key.dataset.fill,'true');assert.strictEqual(key.dataset.digit,'false');assert.strictEqual(key.disabled,true);
 c.state.physical_lighting={13:0,12:1};c.renderMechanical();assert.strictEqual(key.dataset.fill,'false');assert.strictEqual(key.dataset.digit,'true');
}
// Fixed V12 presentation receives the real redacted snapshot through the
// existing phone bridge. This tests that interface without private CAD bytes.
function fixedFrameProjection(){
 if(!phone.includes('clinic-device'))return; // exact original has no fixed camera
 const map={1:[14,15],2:[13,12],3:[10,11],4:[9,8],5:[6,7],6:[3,2,4,5],7:[1,0,17,16]};
 const keys=new Map(Object.keys(map).map(id=>[Number(id),{dataset:{},setAttribute(){}}]));
 let connected=true,inputReady=true;const frames=[];
 const stage={dispatchEvent:event=>{assert.equal(event.type,'clinic-device');frames.push(JSON.parse(JSON.stringify(stage._clinicFrame)));return true;}};
 const c=vm.createContext({Event,keys,channels:map,stage,
  connected:()=>connected,bridge:{media:()=>({inputReady})},state:null,
  simulator:null,model:null,input:{pressed:()=>new Set()},canMutate:()=>false});
 vm.runInContext(phone.slice(phone.indexOf('function renderMechanical('),phone.indexOf('function cleanup(')),c);
 for(const simulated of [false,true])for(let channel=0;channel<18;channel++){
  const lights=Object.fromEntries(Array.from({length:18},(_,i)=>[i,Number(i===channel)]));
  c.state={session:{handset_up:true},physical_lighting:simulated?{17:1}:lights,canonical_state:{silent_mode:channel%2===0}};
  c.simulator=simulated?{devices:{lighting:lights,handset:{state:'down'},buttons:[]}}:null;
  c.renderMechanical();
  assert.deepStrictEqual(frames.at(-1),{silentMode:channel%2===0,lights,handset:simulated?'down':'up'});
  for(const [id,key] of keys)for(const [offset,role] of ['fill','digit','symbol'].entries())
   assert.equal(key.dataset[role],String(map[id][offset]===channel),role+' follows only its logical channel');
 }
 c.state={session:{handset_up:true},physical_lighting:{}};c.renderMechanical();assert.strictEqual(frames.at(-1).silentMode,null,'missing source flag cannot imply sound mode');
 for(const blocked of ['disconnect','admission','missing']){
  connected=blocked!=='disconnect';inputReady=blocked!=='admission';
  if(blocked==='missing')c.state=null;
  c.renderMechanical();assert.deepStrictEqual(frames.at(-1),{silentMode:null,lights:null,handset:'unknown'},blocked+' cannot project stale physical light');
 }
 console.log('V12 fixed projection: every 18 target channels in simulator and physical observer, independent roles and stale snapshot fence passed');
}
async function physicalObserver(){
 const h=setup();h.context.current=null;
 const value={session:{state:'IDLE',node:'root_menu',handset_up:false},transport:{hardware:{connected:true,transport_mode:'physical',acceptance:'physical'}},physical_lighting:{14:1,15:0},commands:[],latencies:[],results:[],errors:[],events:[],raw_frames:[],lighting:{}};
 h.context.render(value);
 assert.strictEqual(h.context.document.body.dataset.panelMode,'observer');
 assert.match(h.fields['phone-context'].textContent,/Физический телефон.*динамик платы/);
 assert.match(h.fields['phone-render-notice'].textContent,/Фактический свет.*на устройстве/);
 for(const id of ['phone-start','phone-end','phone-skip-interview'])assert.strictEqual(h.fields[id].hidden,true);
 for(const id of ['phone-handset','phone-reset','phone-sound','phone-microphone','phone-text'])assert.strictEqual(h.fields[id].disabled,true);
 await h.fields['handset-up'].onclick();assert.strictEqual(h.requests.length,0,'observer has no simulator command transport');
 h.context.fetch=()=>{throw new Error('physical observer cannot request the simulator journal');};
 await h.fields['phone-refresh-journal'].onclick();await h.fields['phone-sound'].onclick({detail:0});await h.fields['phone-reset'].onclick();assert.strictEqual(h.requests.length,0);
 vm.runInContext(source.slice(source.indexOf('function speakCommands('),source.indexOf('function interactionGuide(')),h.context);
 h.context.speakCommands({...value,commands:[{type:'PlayAudio',payload:{}}]});
 vm.runInContext(source.slice(source.indexOf('function microphoneEligible('),source.indexOf('function microphoneAccepting(')),h.context);
 assert.strictEqual(h.context.microphoneEligible(),false,'physical observer never admits the browser microphone');
 const paths=[];Object.assign(h.context,{refreshInFlight:null,lastHealthRefresh:0,HEALTH_REFRESH_MS:1000,healthSnapshot:null,readinessSnapshot:null,AbortController,refreshAbortController:null,fetchWithTimeout:async path=>{paths.push(path);return {json:async()=>value};}});
 vm.runInContext(source.slice(source.indexOf('async function refresh('),source.indexOf('function stopPolling(')),h.context);
 await h.context.refresh({includeStatus:false});assert.deepStrictEqual(paths,['/stand/state'],'phone polling uses the supported public snapshot in physical mode');
 h.context.HEALTH_REFRESH_MS=0;
 h.context.fetchWithTimeout=async path=>({json:async()=>path==='/health'?{phone_connected:true}:{ready:true}});
 await h.context.refresh({includeState:false});
 assert.strictEqual(h.fields['phone-connection'].textContent,'Телефон подключён');
 h.context.fetchWithTimeout=async path=>{if(path==='/health')throw new Error('unavailable');return {json:async()=>({ready:false})};};
 await h.context.refresh({includeState:false});
 assert.strictEqual(h.fields['phone-connection'].textContent,'Ожидаем состояние USB');
 assert(!h.fields['phone-instruction'].textContent.includes('Управляйте'));
 h.context.fetchWithTimeout=async path=>({json:async()=>path==='/health'?{phone_connected:false,audio_input_ready:false}:{ready:false}});
 await h.context.refresh({includeState:false});
 assert.match(h.fields['phone-instruction'].textContent,/микрофон/);
 assert.strictEqual(h.requests.length,0);
}
async function keyAdmission(){
 const h=setup();
 const s=h.state({node:'root_menu',quiet:true});
 s.session.enabled_buttons=[1,2,3,4,5,6,7];
 s.simulator.devices.buttons=s.session.enabled_buttons.map(id=>({id,enabled:true}));
 s.canonical_state.handset='down';
 let tones=0, sent=[];
 const listeners={},doc=h.context.document;
 h.context.window.addEventListener=(event,fn)=>{listeners[event]=fn;};
 h.context.window.AudioContext=class {
    constructor(){this.state='running';this.currentTime=0;}
    createOscillator(){tones++;throw new Error('tone probe');}
 };
 doc.querySelectorAll=selector=>selector==='[data-phone-key]' ? [1,2,3].map(id=>({
   dataset:{phoneKey:String(id)},setAttribute(){},getAttribute(){return '';},style:{removeProperty(){}},addEventListener(){}
 })) : [];
 h.context.audioReady=false;
 h.context.current=null;
 h.context.post=async(path,b)=>{sent.push(b);return null;};
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),h.context);
 vm.runInContext(phone.slice(phone.indexOf('function mountPhone')),h.context);
 h.context.render(s);
 const edge=(kind,key)=>listeners[kind]({button:0,key:String(key),code:'Digit'+key,preventDefault(){}});
 edge('keydown',1);
 assert.strictEqual(h.unlocks(),1,'keyboard only must unlock local media at the user gesture');
 assert.strictEqual(sent.length,1,'unlock must not block control dispatch');
 assert.strictEqual(sent[0].press,'press');
 h.unlock({state:'running'});h.context.audioReady=true;await tick();
 edge('keyup',1);await tick();
 edge('keydown',2);edge('keydown',3);edge('keyup',2);edge('keyup',3);await tick();
 assert.strictEqual(tones,0,'no local jingles with the hook down');
 const up=h.state({node:'root_menu',quiet:false,version:2});
 up.session.enabled_buttons=s.session.enabled_buttons;
 up.simulator.devices.buttons=s.simulator.devices.buttons;
 up.canonical_state.handset='up';
 up.session.handset_up=true;up.simulator.devices.handset.state='up';
 h.context.render(up);
 edge('keydown',1);edge('keydown',3);edge('keyup',1);edge('keyup',3);await tick();
 assert.strictEqual(tones,2,'release or acknowledgement must not replay held tones');
 assert.strictEqual(sent.filter(item=>item.action!=='button').length,0,'no media grant and no hook injection');
 assert.strictEqual(sent.filter(item=>item.press==='release').length,5);
}
function observerHardware(){
 const h=setup(),value={session:{state:'NONE',node:null,handset_up:false,enabled_buttons:[6]},
   canonical_state:{},transport:{hardware:{acceptance:'physical'}},events:[],commands:[],errors:[],results:[],latencies:[],lighting:{}};
 const base={phone_connected:false,hardware_mode:'physical',status:'degraded',hid:{status:'active'},
  audio_input_ready:true,audio_output_ready:true,lighting:{status:'available'}};
 for(const [part,word] of [[{audio_input_ready:false},'микрофон'],[{audio_output_ready:false},'динамик'],
  [{hid:{physical_ready:false}},'кнопки и трубку'],[{lighting:{status:'unavailable'}},'подсветку']]){
  h.context.healthSnapshot={...base,...part,audio_fault:'PRIVATE'};
  h.context.render(value);
  assert(h.fields['phone-instruction'].textContent.includes(word));
  assert.doesNotMatch(h.fields['phone-connection'].textContent,/не подключён/);
  assert.doesNotMatch(h.fields['phone-instruction'].textContent,/снимите трубку|PRIVATE/);
 }
 assert.strictEqual(h.requests.length,0);
}
function observerAdvice(){
 const h=setup();
 const session={state:'ACTIVE',node:'bear_dialogue',handset_up:true,enabled_buttons:[7]};
 const redacted={mode:'bear_dialogue',handset:'up',expected_inputs:['speech','button_7']};
 const fills=[1,3,6,9,10,13,14];
 const input={stand_status:{state:'active'}};
 const healthy={phone_connected:true,hardware_mode:'physical',status:'ready',audio_input_ready:true,audio_output_ready:true};
 const value={session,canonical_state:redacted,audio_status:'idle',audio_input:input,
  transport:{hardware:{connected:true,transport_mode:'physical',acceptance:'physical'}},
  lighting_effects:{effect:'breathing',phase:'listening',breathing_elements:fills},
  commands:[],latencies:[],results:[],errors:[],events:[],raw_frames:[],lighting:{}};
 function show(change={},health=healthy){
  h.context.healthSnapshot=health;
  h.context.render({...value,...change});
  for(const id of ['phone-handset','phone-reset','phone-sound','phone-microphone','phone-text'])assert.strictEqual(h.fields[id].disabled,true);
  return h.fields['phone-instruction'].textContent;
 }
 assert.match(show(),/огоньков.*ответить/);
 for(const change of [
   {session:{...session,handset_up:false}},
   {audio_status:'playing'},
   {audio_input:{stand_status:{state:'failed'}}},
   {session:{...session,enabled_buttons:[1,7]}},
   {canonical_state:{...redacted,expected_inputs:['button_1','button_7']}},
   {canonical_state:{...redacted,support_alert:{level:'non_critical'}}},
   {lighting_effects:{...value.lighting_effects,breathing_elements:[3]}},
   {canonical_state:{mode:'safety_stop'}},
 ]) assert.doesNotMatch(show(change),/огоньков.*ответить/);
 const output={lighting_effects:{effect:'breathing',phase:'output',breathing_elements:[3]}};
 assert.match(show({...output,audio_status:'playing'}),/Мишка говорит/);
 assert.doesNotMatch(show({...output,audio_status:'queued'}),/Мишка говорит/);
 const day={session:{...session,node:'schedule_weather',enabled_buttons:[1,2,3,7]},
  canonical_state:{mode:'schedule_weather',handset:'up'},
  lighting_effects:{effect:'breathing',phase:'day_answer',breathing_elements:[13]}};
 assert.match(show({...day,audio_status:'preparing'}),/Готовлю ответ/);
 assert.match(show({...day,audio_status:'playing'}),/Мишка отвечает/);
 assert.doesNotMatch(show({...day,audio_status:'idle'}),/Готовлю ответ/);
 assert.match(show({...day,session:{...day.session,handset_up:false},
  canonical_state:{...day.canonical_state,handset:'down',pending_information_kind:'date'}}),/Выбор принят.*Подними трубку/);
 assert.match(show({session:{state:'NONE',node:null,handset_up:false,enabled_buttons:[6]},canonical_state:{}}),/подними трубку|снимите трубку/i);
 h.context.wsSnapshotReady=false;
 assert.doesNotMatch(show(),/огоньков.*ответить/);
 assert.doesNotMatch(h.fields['phone-handset-badge'].textContent,/поднята/i);
 h.context.wsSnapshotReady=true;
 assert.match(show(),/огоньков.*ответить/);
 assert.strictEqual(h.requests.length,0);
}
function physicalMenuAndQuietHold(){
 const h=setup(), keys=[1,2,3,4,5,6,7];
 const health={status:'ready',phone_connected:true,software_runtime_usable:true,hardware_mode:'physical'};
 const doc=h.context.document;
 const controls=keys.map(id=>({dataset:{phoneKey:String(id)},setAttribute(){},addEventListener(){},style:{removeProperty(){}}}));
 doc.querySelectorAll=s=>s==='[data-phone-key]'?controls:[];
 vm.runInContext(phone.slice(phone.indexOf('function mountPhone')),h.context);
 const state={session:{node:'personal_story_theme',handset_up:false,state:'ACTIVE',enabled_buttons:[1,2,6,7]},
   canonical_state:{mode:'personal_story_theme',handset:'down',silent_mode:true,
     scene_menu_descriptor:{scene:'personal_story_theme',items:[{slot:1,title:'Лес'},{slot:2,title:'Вода'}],buttons:[1,2,6,7]}},
   transport:{hardware:{acceptance:'physical'}},physical_lighting:{2:1},commands:[],events:[],results:[],latencies:[],errors:[]};
 const draw=(status=health)=>{
  h.context.healthSnapshot=status;
  h.context.render(state);
  assert(controls.every(e=>e.disabled));
  assert(h.fields['phone-shortcuts'].hidden);
  return (h.fields['phone-choices'].children||[]).map(e=>e.children[1].textContent);
 };
 assert.deepStrictEqual(Array.from(draw()),['Лес','Вода','Своя сказка','Назад']);
 assert.strictEqual(controls[6].dataset.back,'true');
 for(const field of [{status:'degraded'},{phone_connected:false},{software_runtime_usable:false},
   {audio_input_ready:false},{audio_output_ready:false},{hid:{physical_ready:false}},{lighting:{status:'unavailable'}}]){
  assert(!draw({...health,...field}).length);
  assert.strictEqual(controls[6].dataset.back,'false');
 }
 h.context.wsSnapshotReady=false;
 assert(!draw().length);
 h.context.wsSnapshotReady=true;
 const page=state.canonical_state.scene_menu_descriptor;
 page.buttons=state.session.enabled_buttons=[1,2,7];
 assert(!draw().includes('Своя сказка'));
 state.canonical_state.support_alert={kind:'urgent_safety',level:'urgent'};
 assert(!draw().length);
 delete state.canonical_state.support_alert;
 state.session.node='root_menu';assert(!draw().length);
 state.canonical_state={mode:'root_menu',handset:'down',silent_mode:true};
 state.session.enabled_buttons=keys;
 assert.strictEqual(draw()[6],'Мой день');
 assert.strictEqual(controls[6].dataset.back,'false');
 state.session.node='awaiting_handset';state.session.enabled_buttons=[7];
 state.canonical_state={mode:'awaiting_handset',handset:'down',silent_mode:true,pending_mode:'personal_story_topic'};
 draw();
 assert.match(h.fields['phone-instruction'].textContent,/Подними трубку.*тему.*стрелочку/);
 assert.strictEqual(controls[6].dataset.back,'true');
 state.session.node='idle';state.session.enabled_buttons=[6];
 state.canonical_state={mode:'idle',handset:'down',silent_hold_active:true,silent_hold_step:3};
 draw();assert.match(h.fields['phone-instruction'].textContent,/Держи 6.*3 из 7/);
 state.canonical_state.silent_hold_active=false;
 draw();assert.match(h.fields['phone-instruction'].textContent,/снимите трубку/i);
 assert.strictEqual(h.requests.length,0);
}
function coldBootAndReconnect(){
 const h=setup();
 const cold=()=>{
  const s=h.state({active:false,node:null,version:0});
  s.session.state='NONE'; s.session.enabled_buttons=[6]; s.canonical_state={};
  s.simulator.session.state='NONE';s.simulator.session.node=null;s.simulator.devices.buttons=[1,2,3,4,5,6,7].map(id=>({id,enabled:id===6}));
  return s;
 };
 for(const epoch of [30,31]){
  const value=cold(); value.simulator.epoch=epoch;
  h.context.render(value);
  const helper=h.context.buttonGuide(value);
  assert(!helper.stale);
  assert.deepStrictEqual(Object.keys(helper.labels),['6']);
  assert.match(h.fields['phone-instruction'].textContent,/держи 6.*подними трубку/);
  assert.doesNotMatch(h.fields['phone-instruction'].textContent,/обновятся кнопки/);
  for(const mismatch of [{session:{...value.session,node:'root_menu'}},
           {session:{...value.session,enabled_buttons:[1,2,3,4,5,6,7]}},
           {canonical_state:{mode:'bear_dialogue'}},
           {canonical_state:{mode:'idle',handset:'up',silent_mode:false}},
           {canonical_state:{mode:'idle',handset:'down',silent_hold_active:true}},
           {canonical_state:{mode:'idle',handset:'down',pending_mode:'bear_dialogue'}},
           {simulator:{...value.simulator,session:{...value.simulator.session,interaction_active:true}}}]){
   assert(h.context.buttonGuide({...value,...mismatch}).stale);
  }
 }
 const postHangup=cold();
 postHangup.canonical_state={mode:'idle',handset:'down',expected_inputs:['handset_up'],
  silent_hold_active:false,silent_hold_step:0,silent_mode:false,pending_mode:null,pending_game_id:null};
 h.context.render(postHangup);
 const idleHelper=h.context.buttonGuide(postHangup);
 assert(!idleHelper.stale);
 assert.deepStrictEqual(Object.keys(idleHelper.labels),['6']);
 assert.match(h.fields['phone-instruction'].textContent,/держи 6.*подними трубку/);
 assert.doesNotMatch(h.fields['phone-instruction'].textContent,/обновятся кнопки/);
 assert.strictEqual(h.requests.length,0);
}
function sevenRoles(){
 const h=setup();
 const get=(node,scene={})=>{
  const s=h.state({node});Object.assign(s.canonical_state,scene);
  s.session.enabled_buttons=[1,2,3,4,5,6,7];
  s.simulator.devices.buttons=s.session.enabled_buttons.map(id=>({id,enabled:true}));
  return h.context.buttonGuide(s);
 };
 for(const node of ['menu_ready','root_menu','exhibition_name_question','exhibition_age_selection']){
  const g=get(node);assert(!g.back);assert(g.labels[7]);
 }
 for(const role of ['back','play','hold','confirm']){
  const g=get('game_active',{active_game_id:role==='play'?'quiz':'catch_light',
    game_phase:'playing',game_audio_stage:'playing',game_seven_action:role});
  assert.strictEqual(g.back,role==='back');
 }
 const offer=get('bear_dialogue',{expected_inputs:['button_1','button_7']});
 assert(offer.back&&offer.labels[7].includes('Остаться'));
 assert(get('awaiting_handset').back);
 assert(get('wellbeing_check',{support_question:'listen'}).back);
}
function dayChoices(){
 const h=setup(), value=h.state({node:'schedule_weather'});
 const c=value.canonical_state;
 c.pending_information_kind='date';
 value.session.enabled_buttons=[1,2,3,7];
 c.scene_menu_descriptor={scene:'schedule_weather',buttons:[1,2,3,7],
   items:['Расписание','Дата','Погода'].map((title,i)=>({title,slot:i+1}))};
 value.simulator.devices.buttons=[1,2,3,7].map(id=>({id,enabled:true}));
 c.handset='down';
 value.simulator.session.session_actions=['end'];
 const guide=h.context.buttonGuide(value);
 assert.deepStrictEqual(Object.keys(guide.labels),['1','2','3','7']);
 assert.strictEqual(guide.labels[2],'Дата');
 assert.strictEqual(guide.labels[7],'Назад');
 assert.strictEqual(guide.back,true);
 h.context.render(value);
 const choices=()=>h.fields['phone-choices'].children;
 assert.strictEqual(choices()[3].children[0].textContent.trim(),'←');
 assert(h.fields['phone-sound'].hidden && h.fields['phone-microphone'].hidden);
 assert.doesNotMatch(h.fields['phone-media-status'].textContent,/Подними трубку/);
 assert.deepStrictEqual(Array.from(choices().filter(e=>e['data-selected']),e=>e.dataset.slot),['2']);
 const item2=choices()[1];
 h.context.window.mishkaPhoneMedia();
 assert.strictEqual(choices()[1],item2);
 assert.deepStrictEqual(Array.from(choices().filter(e=>e['data-selected']),e=>e.dataset.slot),['2']);
 value.session.handset_up=true;
 value.simulator.devices.handset.state='up';
 delete c.pending_information_kind;
 value.lighting_effects={phase:'day_answer',effect:'breathing',breathing_elements:[13]};
 value.audio_status='preparing';
 value.simulator.prompt={text:'Подними трубку.'};
 h.context.render(value);
 assert.match(h.fields['phone-instruction'].textContent,/Готовлю ответ/);
 assert(!h.fields['phone-sound'].hidden && !h.fields['phone-microphone'].hidden);
 assert.deepStrictEqual(Array.from(choices().filter(e=>e['data-selected']),e=>e.dataset.slot),['2']);
 assert.doesNotMatch(h.fields['phone-instruction'].textContent,/Подними трубку/);
 assert.doesNotMatch(h.fields['phone-prompt'].textContent,/Подними трубку/);
 value.audio_status='idle';value.lighting_effects={effect:'idle'};value.simulator.journal_cursor++;
 h.context.render(value);
 assert(!choices().some(e=>e['data-selected']));
 const withoutInfo={...value,session:{...value.session,node:'safety_stop'},canonical_state:{mode:'safety_stop'}};
 assert(!h.context.interactionGuide(withoutInfo, {})?.[1]?.includes('Готовлю ответ'));
}
(async()=>{await keyAdmission();observerHardware();observerAdvice();physicalMenuAndQuietHold();coldBootAndReconnect();sevenRoles();dayChoices();quietDayHint();await staleContextEnd();await explicitSound();physicalLighting();fixedFrameProjection();await staleUnlock();await gestureAndQueue();await physicalObserver();console.log('panel audio: explicit media gesture, exact owner/version, End, reconnect, stale FIFO and honest physical observer passed');})().catch(error=>{console.error(error);process.exitCode=1;});
