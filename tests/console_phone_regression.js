'use strict';
const assert=require('assert'),fs=require('fs'),vm=require('vm');
const root=process.argv[2]||'app/foundation/console';
// Model geometry and optional renderer API belong to the preserved original.
// All other behavioral tests continue to exercise the requested live edition.
const classicRoot=fs.existsSync(root+'/classic/phone-model.js')?root+'/classic':root;
const classicPhone=fs.readFileSync(classicRoot+'/phone.js','utf8');
const hasFixedEdition=classicRoot!==root;
const phone=fs.readFileSync(root+'/phone.js','utf8'),source=fs.readFileSync(root+'/console.js','utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const micState=(epoch=3,id='owner')=>({session:{handset_up:true,state:'ACTIVE'},simulator:{epoch,session:{session_id:id},admission:{input_ready:true,connected:true},microphone:{eligible:true}}});
const loadInteraction=context=>vm.runInContext(source.slice(source.indexOf('function interactionActive('),source.indexOf('function sessionActionIsCurrent(')),context);
const loadPanelLifecycle=context=>{
 vm.runInContext(source.slice(source.indexOf('function startPanelLifecycle()'),source.indexOf('function normalizeColor(')),context);
 vm.runInContext(source.slice(source.indexOf("document.addEventListener('visibilitychange'"),source.indexOf("window.addEventListener('keydown', event => {")),context);
};
async function browserLifecycle(){
 const handlers={};let refreshes=0,connects=0,cleanups=0,polls=0;
 const context=vm.createContext({pageLifecycleStopped:false,authBlocked:false,reconnectTimer:null,wsIntentionalClose:false,
  document:{hidden:false,addEventListener:(name,fn)=>handlers[name]=fn},
  window:{addEventListener:(name,fn)=>handlers[name]=fn,clearTimeout(){}},WebSocket:{OPEN:1,CONNECTING:0},ws:null,
  refresh:async()=>{refreshes++;},connect:()=>{connects++;context.ws={readyState:1,close(){this.readyState=3;}};},
  stopPolling:()=>{polls++;},schedulePolling(){},clearMic:()=>{cleanups++;},interruptAudioForInput(){},
 });
 loadPanelLifecycle(context);context.startPanelLifecycle();
 handlers.pageshow({persisted:false});assert.strictEqual(refreshes,1,'initial pageshow does not repeat startup');
 for(let cycle=0;cycle<2;cycle++){
  handlers.pagehide({persisted:true});assert(context.pageLifecycleStopped);
  const before=refreshes;handlers.pageshow({persisted:true});await tick();
  assert(!context.pageLifecycleStopped);assert.strictEqual(refreshes,before+1);assert.strictEqual(connects,cycle+2);
 }
 context.document.hidden=true;handlers.visibilitychange();handlers.pagehide({persisted:true});
 const before=refreshes;handlers.pageshow({persisted:true});await tick();
 assert.strictEqual(refreshes,before,'a hidden BFCache return waits for visibility');
 context.document.hidden=false;handlers.visibilitychange();assert.strictEqual(refreshes,before+1);
 handlers.pagehide({persisted:true});context.authBlocked=true;
 const blockedConnects=connects,blockedRefreshes=refreshes;
 handlers.pageshow({persisted:true});handlers.visibilitychange();await tick();
 assert.strictEqual(connects,blockedConnects);assert.strictEqual(refreshes,blockedRefreshes,'restore cannot bypass authBlocked');
 assert(cleanups>=4&&polls>=4,'hide boundaries retain media and refresh cleanup');
}
async function phoneLifecycle(fixed=false){
 const phoneSource=fixed?phone:classicPhone;
 const {context,fields,snapshot}=snapshotFences(phoneSource),handlers={},imports=[],timers=new Map(),sent=[];
 let timerId=0,created=0,destroyed=0,micStarts=0;
 const listen=(name,fn)=>(handlers[name]||=[]).push(fn);
 const emit=(name,event={})=>{for(const fn of handlers[name]||[])fn(event);};
 context.window.addEventListener=listen;context.document.addEventListener=listen;
 context.setTimeout=(fn,delay)=>{const id=++timerId;timers.set(id,{fn,delay});return id;};
 context.clearTimeout=id=>timers.delete(id);
 const key={dataset:{phoneKey:'1'},style:{removeProperty(){}},setAttribute(){},addEventListener(){}};
 context.document.querySelectorAll=selector=>selector==='[data-phone-key]'?[key]:[];
 context.post=async(path,body)=>{sent.push(body);return null;};context.startMic=async()=>{micStarts++;};
 context.__importPhone=()=>new Promise(resolve=>imports.push(resolve));
 const resolveImport=()=>imports.shift()({createPhoneModel:()=>{created++;return {update(){},destroy(){destroyed++;}};}});
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;context.current=null;
 const state=snapshot(99,100,true);state.simulator.devices.buttons=[{id:1,enabled:true}];context.render(state);
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),context);
 vm.runInContext(phoneSource.slice(phoneSource.indexOf('function mountPhone')).replace("import('./phone-model.js?v=3-fill-channel-fix')",'__importPhone()'),context);
 const mediaTimers=()=>[...timers.values()].filter(timer=>timer.delay===350).length;
 assert.strictEqual(imports.length,fixed?0:1);assert.strictEqual(mediaTimers(),1);
 if(fixed)assert.strictEqual(fields['phone-stage'].dataset.renderer,'fixed','V12 uses its fixed camera, not an absent optional import');
 emit('pageshow',{persisted:false});assert.strictEqual(imports.length,fixed?0:1,'initial pageshow never duplicates the renderer');
 emit('keydown',{key:'1',code:'Digit1',preventDefault(){}});
 assert.strictEqual(sent.length,1);emit('pagehide',{persisted:true});await tick();
 assert.strictEqual(mediaTimers(),0);assert.strictEqual(sent.length,2);assert.strictEqual(sent[1].cancelled,true);
 assert.strictEqual(sent[1].epoch,99,'cancelled press retains its original epoch');
 emit('pageshow',{persisted:true});assert.strictEqual(imports.length,fixed?0:2);
 if(!fixed)resolveImport();await tick();assert.strictEqual(created,0,'pre-hide pending import cannot install its renderer');
 if(!fixed)resolveImport();await tick();assert.strictEqual(created,fixed?0:1);assert.strictEqual(mediaTimers(),1);
 emit('keyup',{key:'1',code:'Digit1',preventDefault(){}});assert.strictEqual(sent.length,2,'late release cannot resurrect an old press');
 emit('pageshow',{persisted:true});await tick();assert.strictEqual(created,fixed?0:1);assert.strictEqual(imports.length,0);assert.strictEqual(mediaTimers(),1);
 context.document.hidden=true;emit('visibilitychange');emit('pagehide',{persisted:true});
 assert.strictEqual(destroyed,fixed?0:1);emit('pageshow',{persisted:true});if(!fixed)resolveImport();await tick();
 assert.strictEqual(created,fixed?0:2);assert.strictEqual(mediaTimers(),0,'hidden return keeps the media timer paused');
 context.document.hidden=false;emit('visibilitychange');assert.strictEqual(mediaTimers(),1);
 emit('pagehide',{persisted:true});context.authBlocked=true;emit('pageshow',{persisted:true});if(!fixed)resolveImport();await tick();
 assert.strictEqual(fields['phone-microphone'].disabled,true);assert.strictEqual(key.disabled,true);
 assert.strictEqual(micStarts,0,'return never grants or restarts microphone capture');
 assert.strictEqual(context.suppressPhoneAudio,true,'return cannot reopen the cleared audio owner');
 assert.strictEqual(context.pendingPCM.length,0);assert.strictEqual(sent.length,2,'restore sends no old gesture or session action');
 assert.strictEqual(mediaTimers(),1,'repeated restore owns a single media timer');
}
async function readinessAdmissionRefresh(){
 const {context,snapshot}=snapshotFences(),requests=[];
 Object.assign(context,{authBlocked:false,wsReloadRequired:false,wsSnapshotReady:true,current:null,
  healthSnapshot:null,readinessSnapshot:null,lastHealthRefresh:0,HEALTH_REFRESH_MS:0,
  refreshInFlight:null,refreshAbortController:null,refreshBackoff:0,POLL_FALLBACK_MS:800,
  stateSnapshotAvailable:false,AbortController,renderRuntimeStatus(){},showError:error=>{throw error;}});
 let ready=false,next;
 const state=(cursor,admitted,instance='a'.repeat(16))=>{
  const value=snapshot(99,cursor,false);
  Object.assign(value.simulator,{instance_id:instance,snapshot_revision:cursor});
  value.simulator.admission.input_ready=admitted;
  return value;
 };
 context.fetchWithTimeout=async path=>{
  requests.push(path);
  return {json:async()=>path==='/ready'?{ready}:path==='/health'?{status:'ok'}:next};
 };
 vm.runInContext(source.slice(source.indexOf('async function refresh('),source.indexOf('function stopPolling(')),context);
 context.render(state(100,false));ready=true;next=state(101,true);
 await context.refresh({includeStatus:true,includeState:false});
 assert(requests.includes('/stand/state'),'healthy status polling must refresh a stale simulator admission even while WS is live');
 assert.strictEqual(context.current,next);
 assert.strictEqual(context.current.simulator.admission.input_ready,true);
 requests.length=0;
 await context.refresh({includeStatus:true,includeState:false});
 assert(!requests.includes('/stand/state'),'unchanged admission does not add a state poll on every health tick');
 ready=false;next=state(102,false);requests.length=0;
 await context.refresh({includeStatus:true,includeState:false});
 assert.strictEqual(context.current,next,'readiness loss also refreshes the input gate');
 context.authBlocked=true;ready=true;next=state(103,true);requests.length=0;
 await context.refresh({includeStatus:true,includeState:false});
 assert(!requests.includes('/stand/state'),'a readiness change cannot bypass authBlocked');
 context.authBlocked=false;context.wsReloadRequired=true;context.wsSnapshotReady=false;
 const retained=context.current;next=state(104,true,'b'.repeat(16));requests.length=0;
 await context.refresh({includeStatus:true,includeState:false});
 assert(requests.includes('/stand/state'));
 assert.strictEqual(context.current,retained,'HTTP readiness refresh cannot replace a different server instance');
 assert.strictEqual(context.wsReloadRequired,true);
 assert.strictEqual(context.wsSnapshotReady,false,'HTTP never verifies the replacement WebSocket');
 assert.strictEqual(context.window.MishkaConsole.media().inputReady,false);
}
function modelKeyTravel(){
 const text=fs.readFileSync(classicRoot+'/phone-model.js','utf8');
 const extrusion=kind=>text.match(new RegExp('const '+kind+'=new THREE.Mesh\\(extruded\\(shape,([^,]+),([^\\)]+)\\)')).slice(1).map(Number);
 const [baseDepth,baseBevel]=extrusion('base'),[capDepth,capBevel]=extrusion('mesh');
 const baseFront=baseDepth+baseBevel,capFront=capDepth+capBevel;
 const rest=Number(text.match(/cap\.position\.z=([^;]+);/)[1]);
 const digitZ=Number(text.match(/digit\.position\.set\([^\n]+,([.\d]+)\);cap\.add\(digit\)/)[1]);
 const symbolZ=Number(text.match(/symbol\.position\.set\([^\n]+,([.\d]+)\);cap\.add\(symbol\)/)[1]);
 const start=text.indexOf('  const animate=now=>'),end=text.indexOf('\n  frame=requestAnimationFrame(animate);',start);
 for(const reduced of [false,true]){
  const keys=new Map(Array.from({length:7},(_,i)=>[i+1,{cap:{position:{z:rest}},pressed:false}]));
  const context=vm.createContext({keys,destroyed:false,lastTime:0,handsetValue:0,up:false,reduced:{matches:reduced},
   handset:{position:{set(){}},rotation:{}},projectControls(){},renderer:{render(){}},scene:{},camera:{},requestAnimationFrame:()=>1,frame:null});
  vm.runInContext(text.slice(start,end)+';globalThis.step=animate;',context);
  let now=0;
  for(const pressed of [true,false,true,false]){
   for(const key of keys.values())key.pressed=pressed;
   for(let frame=0;frame<120;frame++){
    context.step(now+=1000/60);
    for(const [id,key] of keys){
     assert(key.cap.position.z+capFront>baseFront,'pressed/rest cap '+id+' must stay in front of its base');
     assert(key.cap.position.z+digitZ>baseFront,'digit '+id+' must not be occluded by the base');
     if(id>=6)assert(key.cap.position.z+symbolZ>baseFront,'emblem '+id+' must not be occluded by the base');
    }
   }
   for(const key of keys.values())assert(pressed?key.cap.position.z<rest:Math.abs(key.cap.position.z-rest)<1e-6,
    'press visibly travels inward and release restores rest position');
  }
 }
}
function lightingProjection(){
 const phone=classicPhone;
 const modelSource=fs.readFileSync(classicRoot+'/phone-model.js','utf8');
 const css=fs.readFileSync(classicRoot+'/phone.css','utf8'),off='#53626a',on='#ffffff';
 const declarations=selector=>{
  const escaped=selector.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
  const rule=css.match(new RegExp(escaped+'\\s*\\{([^}]+)\\}'));
  assert(rule,'indicator CSS rule exists: '+selector);
  return Object.fromEntries(rule[1].split(';').filter(value=>value.includes(':')).map(value=>{const split=value.indexOf(':');return[value.slice(0,split).trim(),value.slice(split+1).trim()];}));
 };
 const flatOff=declarations('body[data-phone] .phone-key').color;
 const flatDigitOn=declarations('body[data-phone] .phone-key[data-digit="true"] span').color;
 const flatSymbolOn=declarations('body[data-phone] .phone-key[data-symbol="true"] svg').color;
 assert.strictEqual(flatOff,off,'flat OFF indicators are gray rather than luminous white');
 assert.strictEqual(flatDigitOn,on);assert.strictEqual(flatSymbolOn,on);
 for(const name of ['labelMaterial','symbolMaterial'])assert.match(modelSource,new RegExp(name+"=new THREE\\.MeshBasicMaterial\\([^\\n]+color:'"+off+"'"),'initial 3D '+name+' is dim before the first state');
 // Pin the physical contract independently of either browser renderer:
 // button 2 uses channel 13 for its orange fill and 12 for its white digit.
 const expected={1:[14,15],2:[13,12],3:[10,11],4:[9,8],5:[6,7],6:[3,2,4,5],7:[1,0,17,16]};
 const extract=(text,pattern)=>JSON.parse(JSON.stringify(vm.runInNewContext('('+text.match(pattern)[1]+')')));
 const flat=extract(phone,/const channels=(\{[^;]+\});/);
 const three=extract(modelSource,/const CHANNELS = (\{[^;]+\});/);
 assert.deepStrictEqual(flat,expected,'flat phone must follow physical fill/digit channels');
 assert.deepStrictEqual(three,expected,'3D phone must follow physical fill/digit channels');
 const material=()=>({color:{set(value){this.value=value;}},emissiveIntensity:0});
 const keys=new Map(Object.keys(expected).map(id=>[Number(id),{color:'enabled-'+id,material:material(),labelMaterial:material(),symbolMaterial:material()}]));
 const start=modelSource.indexOf('update(simulator,localPressed=new Set(),effect=null)'),end=modelSource.indexOf('destroy()',start);
 const model=vm.runInNewContext('({'+modelSource.slice(start,end)+'})',{keys,CHANNELS:three,Set,up:false});
 const snapshot={devices:{handset:{state:'up'},buttons:[],lighting:{14:1,13:1,10:1,9:1,6:1,3:1,1:1,5:1,16:1}}};
 model.update(snapshot);
 for(const [id,key] of keys){assert.strictEqual(key.material.color.value,'enabled-'+id,'root menu fill remains colored for button '+id);assert.strictEqual(key.material.emissiveIntensity,.32);}
 assert.strictEqual(keys.get(2).labelMaterial.color.value,off,'unlit digit is independent of lit orange fill');
 snapshot.devices.lighting={12:1};model.update(snapshot);
 assert.strictEqual(keys.get(2).material.color.value,'#8b8b8b','white digit alone never lights the orange fill');
 assert.strictEqual(keys.get(2).material.emissiveIntensity,0);
 assert.strictEqual(keys.get(2).labelMaterial.color.value,'#ffffff');
 // Fast contact is local to its actual channel. The partner keeps breathing.
 for(const key of keys.values())key.material.color.clone=()=>key.material.color.value;
 const paced=vm.runInNewContext('({'+modelSource.slice(start,end)+'})',
   {keys,CHANNELS:three,Set,up:false,reduced:{matches:false},performance:{now:()=>123},
    THREE:{Color:class {constructor(value){this.value=value;}}}});
 const chord={effect:'breathing',phase:'press_together',generation:23,transition_ms:1000,
   last_frame:{held_digit:15,transition_overrides_ms:{14:40,15:40,10:60,11:60}}};
 snapshot.devices.lighting={14:1,15:1,13:1};
 paced.update(snapshot,new Set([1]),chord);
 assert.strictEqual(keys.get(1).fillFade.duration,40);
 assert.strictEqual(keys.get(1).labelMaterial.color.value,on);
 assert.strictEqual(keys.get(2).fillFade.duration,1000);
 assert.strictEqual(keys.get(3).fillFade.duration,60);
 paced.update(snapshot,new Set(),{...chord,phase:'day_answer'});
 assert.strictEqual(keys.get(1).fillFade.duration,1000);
 const controls=new Map([6,7].map(id=>[id,{dataset:{},setAttribute(){}}]));
 const context=vm.createContext({simulator:snapshot,model:null,input:{pressed:()=>new Set()},keys:controls,channels:flat,canMutate:()=>true});
 vm.runInContext(phone.slice(phone.indexOf('function renderMechanical('),phone.indexOf('function cleanup(')),context);
 snapshot.devices.buttons=[6,7].map(id=>({id,enabled:true,pressed:false,color:'unchanged'}));
 const styles={};
 controls.set(1,{dataset:{},setAttribute(){},style:{setProperty:(k,v)=>styles[k]=v}});
 snapshot.devices.buttons.push({id:1,enabled:true,pressed:true});
 context.state={lighting_effects:chord};
 context.renderMechanical();
 assert.strictEqual(styles['--indicator-fade-ms'],'40ms');
 assert.strictEqual(controls.get(1).dataset.digit,'true');
 context.state={lighting_effects:{...chord,phase:'day_answer'}};
 context.renderMechanical();
 assert.strictEqual(styles['--indicator-fade-ms'],'160ms');
 context.state=undefined;controls.delete(1);
 const check=(id,fill,digit,symbol,compensation=false)=>{
  const [fillChannel,digitChannel,symbolChannel,compensationChannel]=expected[id];
  snapshot.devices.lighting={[fillChannel]:Number(fill),[digitChannel]:Number(digit),[symbolChannel]:Number(symbol),[compensationChannel]:Number(compensation)};
  context.simulator=snapshot;context.renderMechanical();model.update(snapshot);
  const key=keys.get(id),control=controls.get(id);
  assert.strictEqual(key.labelMaterial.color.value,digit?on:off,'3D digit '+id+' follows only its digit channel');
  assert.strictEqual(key.symbolMaterial.color.value,symbol?on:off,'3D emblem '+id+' follows only its symbol channel');
  assert.strictEqual(control.dataset.digit,String(digit),'flat digit '+id+' follows its physical channel');
  assert.strictEqual(control.dataset.symbol,String(symbol),'flat emblem '+id+' follows its physical channel');
  assert.strictEqual(control.dataset.fill,String(fill));
  assert.strictEqual(control.dataset.digit==='true'?flatDigitOn:flatOff,key.labelMaterial.color.value);
  assert.strictEqual(control.dataset.symbol==='true'?flatSymbolOn:flatOff,key.symbolMaterial.color.value);
  assert.strictEqual(key.material.color.value,fill?'enabled-'+id:'#8b8b8b','indicator channels never alter fill '+id);
  assert.strictEqual(key.material.emissiveIntensity,fill?.32:0);
  const other=keys.get(id===6?7:6);
  assert.strictEqual(other.labelMaterial.color.value,off,'no cross-button digit leak');
  assert.strictEqual(other.symbolMaterial.color.value,off,'no cross-button emblem leak');
 };
 for(const id of [6,7]){
  for(const fill of [false,true])for(const [digit,symbol] of [[false,false],[true,false],[false,true],[true,true]])check(id,fill,digit,symbol);
  check(id,false,false,false,true); // Compensation is a distinct physical channel, not another emblem.
  for(const [digit,symbol] of [[true,true],[false,true],[true,false],[false,false],[true,true],[false,false]])check(id,true,digit,symbol);
 }
 context.bridge={buttonGuide:s=>({labels:{7:'7'},back:s.canonical_state.game_seven_action==='back'})};
 context.state={session:{node:'game_active'},canonical_state:{mode:'game_active',game_seven_action:'play'}};
 for(const role of ['play','back','hold','confirm']){
  context.state.canonical_state.game_seven_action=role;
  snapshot.devices.lighting={0:1};
  context.renderMechanical();const mark=controls.get(7).dataset;
  assert.strictEqual(mark.exit,String(['play','hold'].includes(role)));
  assert.strictEqual(mark.back,String(role==='back'));
  assert.strictEqual(mark.digit,'true','the printed mark never changes the active digit channel');
 }
 context.state=null;
 const fillOrder=[14,13,10,9,6,3,1];
 for(let step=0;step<=7;step++){
  snapshot.devices.lighting=Object.fromEntries(fillOrder.slice(0,step).map(channel=>[channel,1]));
  context.renderMechanical();model.update(snapshot);
  for(const [id,key] of keys){
   assert.strictEqual(key.material.emissiveIntensity,id<=step?.32:0,'cumulative hold fills existing button '+id);
   assert.strictEqual(key.labelMaterial.color.value,off);assert.strictEqual(key.symbolMaterial.color.value,off);
  }
 }
 context.simulator=null;context.renderMechanical();model.update(null);
 for(const id of [6,7]){
  const key=keys.get(id),control=controls.get(id);
  assert.strictEqual(key.labelMaterial.color.value,off);assert.strictEqual(key.symbolMaterial.color.value,off);
  assert.strictEqual(key.material.color.value,'#8b8b8b');assert.strictEqual(key.material.emissiveIntensity,0);
  assert.strictEqual(control.dataset.digit,'false');assert.strictEqual(control.dataset.symbol,'false');assert.strictEqual(control.dataset.fill,'false');
 }
}
async function gestures(){
 const sent=[],errors=[];let now=100,epoch=3,allow=true;
 const context=vm.createContext({performance:{now:()=>now},Map,Set});
 vm.runInContext(phone.slice(phone.indexOf('class DeviceInput'),phone.indexOf('function mountPhone'))+';globalThis.Adapter=DeviceInput;',context);
 const input=new context.Adapter({send:async body=>{sent.push(body);},snapshot:()=>({epoch}),enabled:()=>allow,change:()=>{},error:error=>errors.push(error),clock:()=>now});
 assert(input.press(3));assert(!input.press(3),'repeated keydown does not send another press');
 now+=601;await input.release(3);
 assert.deepStrictEqual(sent.map(v=>v.press),['press','hold','release']);assert.strictEqual(sent[1].duration_ms,601);
 sent.length=0;input.press(7);now+=5001;await input.release(7);
 assert.deepStrictEqual(sent.map(v=>v.press),['press','release'],'7 relies on actual edges and the owned timer, never delayed held metadata');
 assert(!('cancelled' in sent[1]));
 sent.length=0;input.press(2);now+=7000;epoch=4;input.cancel();await tick();
 assert.deepStrictEqual(sent.map(v=>v.press),['press','release'],'cancel never produces a held action');
 assert.strictEqual(sent[1].cancelled,true,'blur/pointer abort is an explicit cancelled release');
 assert(sent.every(v=>v.epoch===3),'release retains the original input epoch');
 allow=false;assert(!input.press(1));assert.strictEqual(input.active.size,0);
 allow=true;sent.length=0;input.send=async body=>{sent.push(body);if(body.press==='hold')throw new Error('hold rejected');};
 input.press(1);now+=800;await input.release(1);
 assert.deepStrictEqual(sent.map(v=>v.press),['press','hold','release'],'release survives a rejected hold');assert.strictEqual(errors.length,1);
 sent.length=0;input.send=async body=>sent.push(body);
 input.press(7,'first-pointer');now+=7000;
 assert(!input.press(7,'second-pointer'));
 await input.release(7,false,'second-pointer');await input.release(7,false,'unaccepted-key');
 assert.deepStrictEqual(sent.map(v=>v.press),['press'],'an unaccepted pointer/key release cannot finish another input owner');
 await input.release(7,false,'first-pointer');
 assert.deepStrictEqual(sent.map(v=>v.press),['press','release']);
}
async function workbenchCancelledRelease(){
 const sent=[],buttonInputs={},buttonRefs=new Map(),listeners=new Map();let now=0;
 const context=vm.createContext({Promise,BUTTON_IDS:[1,7],buttonInputs,buttonRefs,buttonInputOwners:new Map(),buttonGestures:new Map(),buttonTerminals:new Map(),buttonGestureInstance:'test',buttonGestureCounter:0,current:null,showError:error=>{throw error;},session:()=> 'same-session',performance:{now:()=>now},
  post:async(path,body)=>sent.push({path,...body}),$:()=>({append(){}}),
  document:{body:{dataset:{}},activeElement:null,createElement:()=>({classList:{add(){},remove(){}},setAttribute(){},setPointerCapture(){}})},
  window:{addEventListener:(type,handler)=>listeners.set(type,handler)},
 });
 vm.runInContext(source.slice(source.indexOf('function buttonGestureScope('),source.indexOf("$('enable-audio').onclick")),context);
 context.createButtons();const button=buttonRefs.get(7),event={preventDefault(){},pointerId:1};
 await button.onpointerdown(event);now=7000;
 const other={preventDefault(){},pointerId:2};await button.onpointerdown(other);await button.onpointerup(other);await button.onpointercancel(other);
 assert.deepStrictEqual(sent.map(item=>item.path),['/stand/button'],'unaccepted second pointer cannot release or cancel the first');
 await button.onpointercancel(event);await button.onpointerup(event);await button.onlostpointercapture(event);
 assert.deepStrictEqual(sent.map(item=>item.path),['/stand/button','/stand/button-released']);
 assert.strictEqual(sent[1].cancelled,true,'late pointerup cannot turn an abort into exit');
 sent.length=0;await button.onpointerdown(event);now+=7000;
 const released=button.onpointerup(event);await button.onlostpointercapture(event);await released;
 assert.deepStrictEqual(sent.map(item=>item.path),['/stand/button','/stand/button-released']);
 assert(!('cancelled' in sent[1]),'actual pointerup releases before capture-loss cleanup');
 sent.length=0;const legacy=buttonRefs.get(1);await legacy.onpointerdown(event);now+=7000;
 const legacyRelease=legacy.onpointerup(event);await legacy.onlostpointercapture(event);await legacyRelease;
 assert.deepStrictEqual(sent.map(item=>item.path),['/stand/button','/stand/button-long-hold','/stand/button-released']);
 assert(!('cancelled' in sent[2]),'legacy held metadata retains FIFO without turning a real pointerup into cancel');
 vm.runInContext(source.slice(source.indexOf("window.addEventListener('keydown', event => {"),source.indexOf('// Narrow bridge:')),context);
 button.disabled=false;
 const key={preventDefault(){},key:'7',code:'Digit7',repeat:false};
 sent.length=0;await button.onpointerdown(event);now+=6000;
 listeners.get('keydown')(key);listeners.get('keyup')(key);await tick();
 assert.deepStrictEqual(sent.map(item=>item.path),['/stand/button'],'keyboard up cannot release an accepted pointer hold');
 await button.onpointerup(event);assert.strictEqual(sent.length,2);
 sent.length=0;listeners.get('keydown')(key);listeners.get('keydown')(key);now+=6000;
 await button.onpointerdown(other);await button.onpointerup(other);listeners.get('keyup')({...key,code:'Numpad7'});await tick();
 assert.deepStrictEqual(sent.map(item=>item.path),['/stand/button'],'pointer/numpad release cannot finish a different accepted keyboard hold');
 listeners.get('keyup')(key);await tick();assert.strictEqual(sent.length,2);assert(!('cancelled' in sent[1]));
 sent.length=0;listeners.get('keydown')(key);now+=6000;listeners.get('blur')();listeners.get('keyup')(key);await tick();
 assert.strictEqual(sent.length,2);assert.strictEqual(sent[1].cancelled,true,'keyboard blur aborts once and a late keyup cannot exit');
 sent.length=0;listeners.get('keydown')(key);context.document.activeElement={tagName:'INPUT'};now+=6000;
 listeners.get('keyup')(key);await tick();
 assert.strictEqual(sent.length,2,'matching accepted keyboard release survives focus moving into a text field');
 sent.length=0;listeners.get('keydown')(key);let prevented=false;
 listeners.get('keyup')({...key,preventDefault(){prevented=true;}});await tick();
 assert.strictEqual(sent.length,0,'new text-field keydown remains native');assert.strictEqual(prevented,false,'unowned text-field keyup remains native');
}
async function latePermission(){
 let permission,trackStopped=0,created=0,flushed=0;
 const fields={};const stream={getTracks:()=>[{stop:()=>trackStopped++}]};
 const mediaContext={state:'running',sampleRate:48000,destination:{},createMediaStreamSource:()=>{created++;return{connect:()=>{},disconnect:()=>{}};},createScriptProcessor:()=>({connect:()=>{},disconnect:()=>{}}),createGain:()=>({gain:{},connect:()=>{},disconnect:()=>{}})};
 const context=vm.createContext({
  current:micState(),authBlocked:false,wsSnapshotReady:true,wsReloadRequired:false,mic:null,micStarting:false,micGeneration:0,micOwner:null,window:{},
  ws:{readyState:1,send:()=>{}},WebSocket:{OPEN:1},navigator:{mediaDevices:{getUserMedia:()=>new Promise(resolve=>permission=resolve)}},
  unlockAudio:async()=>mediaContext,session:()=> 'owner',createMicResampler:()=>({flush:()=>flushed++,feed:()=>{},reset:()=>{}}),
  MIC_DUCK_GAIN:.063,MIC_DUCK_ATTACK:.75,MIC_DUCK_RELEASE:.35,micInputGain:1,activeSources:new Set(),
  $:id=>(fields[id]||={}),bytesToB64:()=>'',Float32Array,
 });
 const start=source.indexOf('function microphoneEligible()'),end=source.indexOf("$('mic').onclick",start);
 loadInteraction(context);
 vm.runInContext(source.slice(start,end),context);
 const pending=context.startMic();await tick();assert(context.micStarting);
 const hideHandlers={};
 Object.assign(context,{pageLifecycleStopped:false,reconnectTimer:null,document:{hidden:false},stopPolling(){},interruptAudioForInput(){}});
 context.window.addEventListener=(name,fn)=>hideHandlers[name]=fn;
 context.ws.close=()=>{};
 vm.runInContext(source.slice(source.indexOf("window.addEventListener('pagehide'"),source.indexOf("window.addEventListener('keydown', event => {")),context);
 hideHandlers.pagehide({persisted:true});permission(stream);await pending;
 assert.strictEqual(trackStopped,1,'permission resolved after hangup stops every returned track');
 assert.strictEqual(created,0,'late permission never creates a capture node');assert.strictEqual(context.mic,null);assert.strictEqual(flushed,0,'cleanup never flushes captured speech');
 const active=context.startMic();await tick();permission(stream);await active;
 assert(context.mic,'explicit enable starts a real capture path');assert.strictEqual(created,1);
 context.current.simulator.microphone.eligible=false;context.clearMic();
 assert.strictEqual(trackStopped,2);assert.strictEqual(context.mic,null);assert.strictEqual(flushed,0);
}
async function microphoneWireFlow(){
 const sent=[],fields={};let stopped=0;
 let echoCancellation=true;
 const track={stop:()=>stopped++,getSettings:()=>({echoCancellation})};
 const stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
 const mediaContext={state:'running',sampleRate:48000,destination:{},createMediaStreamSource:()=>({connect:()=>{},disconnect:()=>{}}),createScriptProcessor:()=>({connect:()=>{},disconnect:()=>{}}),createGain:()=>({gain:{},connect:()=>{},disconnect:()=>{}})};
 const context=vm.createContext({
  current:micState(),authBlocked:false,wsSnapshotReady:true,wsReloadRequired:false,mic:null,micStarting:false,micGeneration:0,micOwner:null,window:{},
  ws:{readyState:1,send:value=>sent.push(JSON.parse(value))},WebSocket:{OPEN:1},
  navigator:{mediaDevices:{getUserMedia:async()=>stream}},unlockAudio:async()=>mediaContext,session:()=> 'owner',
  MIC_DUCK_GAIN:.063,MIC_DUCK_ATTACK:.75,MIC_DUCK_RELEASE:.35,micInputGain:1,activeSources:new Set(),
  $:id=>(fields[id]||={}),btoa:value=>Buffer.from(value,'binary').toString('base64'),Float32Array,
 });
 const start=source.indexOf('function bytesToB64('),end=source.indexOf("$('mic').onclick",start);
 loadInteraction(context);
 vm.runInContext(source.slice(start,end),context);
 await context.startMic();
 const process=context.mic.node.onaudioprocess;
 for(let i=0;i<6;i++)process({inputBuffer:{getChannelData:()=>new Float32Array(1024).fill(.25)}});
 assert(sent.length>0,'actual capture/resampler sends WS microphone frames');
 for(const frame of sent){
  assert.strictEqual(frame.type,'audio_pcm');assert.strictEqual(frame.session_id,'owner');
  assert.strictEqual(frame.sample_rate,16000);assert.strictEqual(Buffer.from(frame.data_b64,'base64').length,512*4);
 }
 const count=sent.length;context.current.simulator.microphone.eligible=false;context.syncMicAdmission();
 process({inputBuffer:{getChannelData:()=>new Float32Array(1024)}});
 assert.strictEqual(sent.length,count,'authoritative disallowance blocks more microphone PCM');
 assert(context.mic,'temporary disallowance retains the enabled microphone');assert.strictEqual(stopped,0);
 context.current.simulator.microphone.eligible=true;context.syncMicAdmission();
 assert.strictEqual(context.microphoneAccepting(),true);
 for(let i=0;i<2;i++)process({inputBuffer:{getChannelData:()=>new Float32Array(1024).fill(.75)}});
 assert(sent.length>count,'intake resumes without another permission request');
 const resumed=Buffer.from(sent[count].data_b64,'base64');
 assert.strictEqual(resumed.readFloatLE(0),.75,'old resampler tail is discarded at the pause boundary');
 context.activeSources.add({});
 for(const node of ['game_menu','fixed_story_menu']){
  context.current.session.node=node;context.mic.resampler.reset();context.micInputGain=1;
  const before=sent.length;
  for(let i=0;i<6;i++)process({inputBuffer:{getChannelData:()=>new Float32Array(1024).fill(.25)}});
  assert.strictEqual(Buffer.from(sent[before].data_b64,'base64').readFloatLE(0),.25,'owned catalogue narration keeps the real microphone signal');
 }
 context.current.session.node='bear_dialogue';context.mic.resampler.reset();
 for(let i=0;i<20;i++)process({inputBuffer:{getChannelData:()=>new Float32Array(1024).fill(.25)}});
 const ordinaryPCM=Buffer.from(sent.at(-1).data_b64,'base64').readFloatLE(0);
 assert.strictEqual(ordinaryPCM,.25,'verified browser AEC preserves the child onset during ordinary output');
 echoCancellation=false;
 const unprotected=sent.length;
 for(let i=0;i<6;i++)process({inputBuffer:{getChannelData:()=>new Float32Array(1024).fill(.25)}});
 assert.strictEqual(sent.length,unprotected,'without actual AEC, output cannot feed its own voice back');
 echoCancellation=true;
 for(let i=0;i<6;i++)process({inputBuffer:{getChannelData:()=>new Float32Array(1024).fill(.75)}});
 assert.strictEqual(Buffer.from(sent[unprotected].data_b64,'base64').readFloatLE(0),.75,'protection recovery does not prepend stale output PCM');
 context.activeSources.clear();
 process({inputBuffer:{getChannelData:()=>new Float32Array(1024).fill(.75)}});
 const beforeStop=sent.length;context.stopMic();assert.strictEqual(stopped,1);
 assert.strictEqual(sent.at(-1).type,'flush_audio','explicit stop terminates the current capture');
 assert(sent.length>beforeStop+1,'explicit stop flushes the remaining PCM first');
 assert.strictEqual(sent.filter(frame=>frame.type==='flush_audio').length,1);
 context.stopMic();const stoppedCount=sent.length;
 process({inputBuffer:{getChannelData:()=>new Float32Array(1024)}});
 assert.strictEqual(sent.length,stoppedCount,'late callback and repeated stop cannot send after cleanup');
 for(const change of [s=>s.simulator.epoch++,s=>s.simulator.session.session_id='new-owner',s=>s.simulator.admission.input_ready=false,s=>s.session.handset_up=false]){
  context.current=micState();await context.startMic();assert(context.mic);change(context.current);context.syncMicAdmission();assert.strictEqual(context.mic,null,'terminal context change closes capture');
 }
 context.current=micState();context.current.session.handset_up=false;context.current.simulator.session.interaction_active=true;
 await context.startMic();assert(context.mic,'explicit microphone enable accepts the current logical panel owner with real handset DOWN');
 context.current.simulator.session.interaction_active=false;context.syncMicAdmission();assert.strictEqual(context.mic,null,'logical End closes capture without inventing a physical edge');
 context.current=micState();await context.startMic();context.ws={readyState:1,send:()=>{throw new Error('stale capture sent to replacement socket');}};context.stopMic();assert.strictEqual(context.mic,null);
}
function snapshotFences(phoneSource=phone){
 const fields={},updates=[],speeches=[];
 const field=id=>(fields[id]||={value:'stand',textContent:'',dataset:{},classList:{add:()=>{},remove:()=>{},toggle:()=>{},contains:()=>true},setAttribute:()=>{},addEventListener:()=>{},replaceChildren:()=>{},style:{removeProperty:()=>{}},focus:()=>{},dispatchEvent:e=>{assert.equal(e.type,'clinic-device');return true;}});
 const context=vm.createContext({Event,current:null,finishInvitation:()=>{},suppressPhoneAudio:false,audioReconnectPending:false,authBlocked:false,wsSnapshotReady:true,wsReloadRequired:false,mic:null,micStarting:false,audioRetry:null,failedPCMOwner:null,pcmPlaybackError:null,pcmTextAttempt:0,clearPCMPlaybackError:()=>{},firstSnapshotRendered:false,lastSpokenCommand:0,audioReady:true,
  normalizeState:value=>value,showError:error=>{throw error;},$:field,document:{getElementById:field,querySelector:()=>null},
  window:{mishkaPhoneUpdate:value=>updates.push(value)},validateButtonContract:()=>({valid:true}),
  renderButtonLegend:()=>{},clearMic:()=>{},interruptAudioForInput:()=>{},syncMicAdmission:()=>{},buttonLegendSummary:()=>'',microphoneAccepting:()=>false,cardStatusProjection:()=>({label:'',tone:''}),setRuntimeValue:()=>{},
  renderLog:()=>{},renderHumanLog:()=>{},eventSummary:()=>{},resultSummary:()=>{},renderAudioStatus:()=>{},renderStoryStatus:()=>{},renderRuntimeStatus:()=>{},
  deriveLEDState:()=>({}),normalizeLightingState:()=>({valid:true,state:{}}),renderButtons:()=>{},renderLightingElements:()=>{},renderLiveDialogue:()=>{},speakCommands:value=>speeches.push(value),
 });
 // Load the actual button/LED contract alongside isolated render functions.
 vm.runInContext(source.slice(source.indexOf('const BUTTON_IDS'),source.indexOf('const LED_COLORS =')),context);
 const interactionStart=source.indexOf('function interactionActive(');
 vm.runInContext(source.slice(source.indexOf('function audioRetryText('),source.indexOf('function outputLiveEntries(')),context);
 if(interactionStart>=0)vm.runInContext(source.slice(interactionStart,source.indexOf('function personalStoryCancelAvailable(',interactionStart)),context);
 const helperStart=source.indexOf('function simulatorSnapshotIsCurrent(');
 const start=helperStart>=0?helperStart:source.indexOf('function render(state)');
 const end=source.indexOf('function normalizeLightingState(',start);
 vm.runInContext(source.slice(start,end),context);
 vm.runInContext(source.slice(source.indexOf('function interactionGuide('),source.indexOf('function enqueuePCM(')),context);
 const snapshot=(epoch,cursor,up,version=0)=>({
  session:{state:up?'ACTIVE':'ENDED',handset_up:up,node:up?'root_menu':'session_closed',enabled_buttons:[]},
  simulator:{epoch,journal_cursor:cursor,session:{session_id:'stand',context_generation:0,state_version:version},microphone:{eligible:up},admission:{input_ready:true,connected:true},devices:{handset:{state:up?'up':'down'},buttons:[],lighting:{},rfid:{},audio:{}},fault:{}},
  commands:[],latencies:[],results:[],errors:[],events:[],raw_frames:[],lighting:{},
 });
 const ended=snapshot(8,20,false,10);context.render(ended);
 const count=updates.length;
 context.render(snapshot(7,19,true,9));
 assert.strictEqual(context.current,ended,'late pre-hangup snapshot cannot replace canonical ended state');
 assert.strictEqual(context.suppressPhoneAudio,true,'stale handset-up cannot reopen the local audio fence');
 assert.strictEqual(updates.length,count,'stale snapshot cannot reach phone controls');
 assert.strictEqual(speeches.length,count,'stale snapshot cannot enter owned asset playback');
 context.render(snapshot(8,19,true,8));
 assert.strictEqual(context.current,ended,'same-epoch older journal snapshot cannot roll the UI back');
 const relift=snapshot(8,21,true,1);context.render(relift);
 assert.strictEqual(context.current,relift,'new input may recreate stand session with lower state_version');
 assert.strictEqual(context.suppressPhoneAudio,false,'fresh canonical relift restores media');
 const reset=snapshot(9,22,false,0);context.render(reset);
 assert.strictEqual(context.current,reset,'new reset epoch is accepted');
 assert.strictEqual(context.suppressPhoneAudio,true);
 context.render(snapshot(8,999,true,999));
 assert.strictEqual(context.current,reset,'older epoch remains invalid even with larger cursor or state_version');
 const malformed=snapshot(10,23,true);malformed.simulator.epoch='10';context.render(malformed);
 assert.strictEqual(context.current,reset,'invalid epoch cannot reopen media');
 const missing=snapshot(10,23,true);delete missing.simulator;context.render(missing);
 assert.strictEqual(context.current,reset,'a known simulator cannot be replaced by an unversioned snapshot');
 // Exercise the actual WebSocket close/reconnect handlers and actual render.
 Object.assign(context,{
  ws:null,pageLifecycleStopped:false,wsIntentionalClose:false,console,
  location:{protocol:'https:',host:'local.test'},apiPath:value=>value,
  startWebsocketHeartbeat:()=>{},stopWebsocketHeartbeat:()=>{},
  scheduleReconnect:()=>{},schedulePolling:()=>{},stopPolling:()=>{},cancelOrdinaryPosts:()=>{},refresh:async()=>{},
  interruptAudioForInput:()=>{},parseMessage:JSON.parse,
  WebSocket:class {static OPEN=1;static CONNECTING=0;constructor(){this.readyState=1;}},
 });
 context.document.hidden=false;
 Object.assign(context,{
  post:async()=>null,unlockAudio:async()=>{},startMic:async()=>{},stopMic:()=>{},microphoneAccepting:()=>false,
  activeSources:new Set(),pendingPCM:[],postQueue:[],activePost:null,
  setTimeout:()=>0,clearTimeout:()=>{},performance:{now:()=>0},
 });
 Object.assign(context.document,{querySelectorAll:()=>[],addEventListener:()=>{},body:{dataset:{phone:'true'}}});
 context.window.addEventListener=()=>{};
 // Mount the actual phone on the actual console bridge. Its disconnect callback
 // used to call cleanup() and accidentally erase the console's reconnect intent.
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),context);
 vm.runInContext(phoneSource,context);
 assert.strictEqual(typeof context.window.mishkaPhoneConnection,'function');
 context.buttonRefs=new Map();
 vm.runInContext(source.slice(source.indexOf('function clearDiagnosticKeyNames('),source.indexOf('function renderButtons(')),context);
 const connectStart=source.indexOf('function connect()'),connectEnd=source.indexOf('async function fetchWithTimeout(',connectStart);
 Object.assign(context,{wsButtonSockets:new Map(),wsButtonAcks:new Map(),wsButtonRequest:0});
 vm.runInContext(source.slice(source.indexOf('function rejectButtonAcks('),source.indexOf('function postAdmissionAvailable(')),context);
 vm.runInContext(source.slice(connectStart,connectEnd),context);
 context.render(snapshot(9,24,true));
 context.connect();context.ws.onopen();
 context.ws.onclose();
 assert.strictEqual(context.suppressPhoneAudio,true,'disconnect immediately blocks PCM');
 context.connect();context.ws.onopen();
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:snapshot(9,25,true)})});
 assert.strictEqual(context.suppressPhoneAudio,false,'new connection restores PCM from current handset-up snapshot without requiring relift');
 assert.strictEqual(context.window.MishkaConsole.media().inputReady,true,'accepted same-epoch snapshot enables this connection');
 assert.strictEqual(fields['phone-handset-badge'].textContent,'Трубка поднята');
 const oldSocket=context.ws;
 context.ws.onclose();
 assert.strictEqual(fields['phone-mode-badge'].textContent,'Режим неизвестен');
 assert.strictEqual(fields['phone-shortcuts'].hidden,true);
 assert.strictEqual(fields['phone-prompt'].textContent,'Нет свежих данных.');
 assert.strictEqual(fields['phone-handset-badge'].textContent,'Трубка: нет данных');
 context.connect();context.ws.onopen();
 assert.strictEqual(fields['phone-handset-badge'].textContent,'Трубка: нет данных');
 assert.strictEqual(context.window.MishkaConsole.media().inputReady,false,'open socket waits for its own accepted state');
 assert.strictEqual(fields['phone-text'].disabled,true);assert.strictEqual(fields['phone-microphone'].disabled,true);
 assert.strictEqual(fields['phone-handset'].disabled,false,'cleanup remains available while snapshot is pending');
 const beforeOld=context.current;
 oldSocket.onmessage({data:JSON.stringify({type:'stand_state',state:snapshot(99,999,true)})});
 assert.strictEqual(context.current,beforeOld,'late old-socket state cannot cross the connection boundary');
 context.render(snapshot(9,26,true));
 assert.strictEqual(context.suppressPhoneAudio,true,'HTTP polling cannot restore disconnected audio');
 assert.strictEqual(context.window.MishkaConsole.media().inputReady,false,'old-process HTTP cannot verify the replacement socket');
 context.showError=()=>{};
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:snapshot(0,0,true)})});
 assert.strictEqual(context.suppressPhoneAudio,true,'lower epoch cannot restore PCM');
 assert.strictEqual(context.window.MishkaConsole.media().reloadRequired,true);
 assert.strictEqual(fields.connection.textContent,'Обновите страницу');
 assert.match(fields['phone-instruction'].textContent,/Обновите страницу/);
 assert.strictEqual(fields['phone-text'].disabled,true);assert.strictEqual(fields['phone-microphone'].disabled,true);
 assert.strictEqual(fields['phone-handset'].disabled,false);assert.strictEqual(fields['phone-reset'].disabled,false);
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:snapshot(0,10,true)})});
 context.render(snapshot(0,20,true));
 assert.strictEqual(context.current.simulator.epoch,9,'new process cannot erase the retained epoch fence');
 context.render(snapshot(12,100,true));
 assert.strictEqual(context.window.MishkaConsole.media().inputReady,false,'even an accepted old-process HTTP snapshot cannot clear reload admission');
 context.audioReconnectPending=false; // explicit local cleanup revokes reconnect recovery
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:snapshot(12,101,true)})});
 assert.strictEqual(context.suppressPhoneAudio,true,'local cleanup remains suppressed despite later handset-up snapshot');
 context.audioReconnectPending=true;context.authBlocked=true;
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:snapshot(12,102,true)})});
 assert.strictEqual(context.suppressPhoneAudio,true,'auth block prevents reconnect audio recovery');
 return {context,fields,snapshot};
}
function serverInstanceRecovery(){
 const {context,fields,snapshot}=snapshotFences();
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=false;context.current=null;
 const captured=(id,revision,cursor=0)=>{const value=snapshot(0,cursor,false);Object.assign(value.simulator,{instance_id:id,snapshot_revision:revision});return value;};
 const old=captured('a'.repeat(16),500);context.render(old);
 context.ws=null;context.connect();context.ws.onopen();
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:captured('b'.repeat(16),1)})});
 assert.strictEqual(context.current,old,'a fresh server incarnation cannot replace retained state');
 assert.strictEqual(context.wsReloadRequired,true,'restart at identical epoch/cursor still offers reload');
 assert.strictEqual(fields.connection.textContent,'Обновите страницу');
 // A delayed first WS snapshot from the same process is ordinary transport reordering.
 context.current=null;context.wsReloadRequired=false;context.wsSnapshotReady=false;
 context.render(captured('b'.repeat(16),10,10));
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:captured('b'.repeat(16),9,9)})});
 assert.strictEqual(context.wsReloadRequired,false,'same-instance delivery delay is not a restart');
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:captured('b'.repeat(16),11,11)})});
 assert.strictEqual(context.wsSnapshotReady,true,'a later same-instance frame restores admission');
}
async function handsetGeneration(){
 const {context,fields,snapshot}=snapshotFences(),requests=[];
 let permission;
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;context.current=null;context.render(snapshot(10,30,false));
 context.recordLiveInput=()=>{};context.recordLiveResult=()=>{};context.AbortController=AbortController;context.session=()=> 'stand';
 context.fetchWithTimeout=(path,options)=>new Promise(resolve=>requests.push({path,options,resolve:()=>resolve({})}));
 vm.runInContext(source.slice(source.indexOf('const MAX_PENDING_POSTS ='),source.indexOf('function recordLiveInput(')),context);
 context.wsSnapshotReady=false;context.wsReloadRequired=true;
 await assert.rejects(context.post('/stand/text',{text:'old context'}),/Обновите страницу/);
 await assert.rejects(context.post('/stand/simulator/action',{action:'button',button_id:1,press:'press'}),/Обновите страницу/);
 assert.strictEqual(requests.length,0,'unverified input never reaches transport');
 const cleanup=context.post('/stand/simulator/action',{action:'reset'});await tick();
 assert.strictEqual(requests.length,1,'reset remains available without a verified socket');requests[0].resolve();await cleanup;requests.length=0;
 context.wsReloadRequired=false;context.wsSnapshotReady=true;
 context.unlockAudio=async()=>{};
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),context);
 // Remount so gestures capture the real FIFO bridge instead of a test send shim.
 vm.runInContext(phone.slice(phone.indexOf('function mountPhone')),context);
 const lift=fields['phone-handset'].onclick();await tick();
 assert.strictEqual(fields['phone-handset'].disabled,false,'pending lift leaves urgent hangup available');
 assert.strictEqual(fields['phone-handset'].textContent,'Положить трубку');
 const down=fields['phone-handset'].onclick();await tick();
 assert.deepStrictEqual(requests.map(r=>JSON.parse(r.options.body).state),['up','down']);
 assert(requests[0].options.signal.aborted,'urgent down aborts the outstanding lift through the actual FIFO');
 requests[1].resolve();await down;requests[0].resolve();await lift;
 assert.strictEqual(fields['phone-handset'].textContent,'Поднять трубку','late lift completion cannot revive pending UI');
 context.unlockAudio=()=>new Promise(resolve=>permission=resolve);
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),context);
 vm.runInContext(phone.slice(phone.indexOf('function mountPhone')),context);
 const lockedLift=fields['phone-handset'].onclick();
 const cancelled=fields['phone-handset'].onclick();await tick();
 assert.strictEqual(requests.length,3);assert.strictEqual(JSON.parse(requests[2].options.body).state,'down');
 permission();await lockedLift;assert.strictEqual(requests.length,3,'late audio unlock cannot submit an obsolete lift');
 requests[2].resolve();await cancelled;
}
async function panelSessionControls(){
 const {context,fields,snapshot}=snapshotFences(),requests=[];let unlock,unlocks=0,stops=0;
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;context.current=null;
 context.recordLiveInput=()=>{};context.recordLiveResult=()=>{};context.AbortController=AbortController;context.session=()=> 'stand';
 context.clearMic=()=>{stops++;};context.interruptAudioForInput=()=>{stops++;};
 context.unlockAudio=()=>{unlocks++;return new Promise(resolve=>unlock=resolve);};
 context.fetchWithTimeout=(path,options)=>new Promise(resolve=>requests.push({path,body:JSON.parse(options.body),signal:options.signal,resolve}));
 vm.runInContext(source.slice(source.indexOf('const MAX_PENDING_POSTS ='),source.indexOf('function recordLiveInput(')),context);
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),context);
 vm.runInContext(phone.slice(phone.indexOf('function mountPhone')),context);
 let cursor=0;
 const state=(active=false,actions=['start'],epoch=20,version=1,node=active?'bear_dialogue':'idle')=>{
  const value=snapshot(epoch,++cursor,false,version);value.session.state=active?'ACTIVE':'IDLE';value.session.node=node;
  Object.assign(value.simulator,{instance_id:'c'.repeat(16)});Object.assign(value.simulator.session,{node,interaction_active:active,interaction_route:active?'panel':null,session_actions:actions});
  value.simulator.microphone.eligible=active;value.canonical_state={mode:node,interaction_active:active};return value;
 };
 const show=(...args)=>{const value=state(...args);context.render(value);return value;};
 show();const start=fields['phone-start'],end=fields['phone-end'],skip=fields['phone-skip-interview'];
 assert.strictEqual(typeof start?.onclick,'function','screen start has an actual action');
 assert.strictEqual(start.hidden,false);assert.strictEqual(end.hidden,true);assert.strictEqual(skip.hidden,true);
 const warming=start.onclick({detail:0});assert.strictEqual(unlocks,1,'native click starts AudioContext unlock synchronously');
 assert.strictEqual(requests.length,0,'no request before unlock');assert.strictEqual(end.hidden,false,'pending start remains cancellable');
 await end.onclick({detail:0});unlock();await warming;assert.strictEqual(requests.length,0,'cancelled pre-submit unlock has no start or end POST');
 const starting=start.onclick({detail:0});unlock();await tick();
 assert.deepStrictEqual(requests[0].body,{action:'start',instance_id:'c'.repeat(16),epoch:20,session_id:'stand',context_generation:0});
 await start.onclick({detail:0});assert.strictEqual(requests.length,1,'pending start is idempotent in UI');
 const beforeStop=stops,ending=end.onclick({detail:0});assert(stops>beforeStop,'end immediately stops local mic/audio before the network');
 assert.strictEqual(requests[0].signal.aborted,true);assert.strictEqual(requests[1].body.action,'end');
 requests[1].resolve({state:state(false,['start'],21)});await ending;requests[0].resolve({state:state(true,['end'],20)});await starting;await tick();
 assert.strictEqual(context.current.simulator.epoch,21,'late start cannot revive an ended owner');
 const fresh=start.onclick({detail:0});unlock();await tick();requests[2].resolve({state:state(true,['end'],21)});await fresh;
 assert.strictEqual(context.current.session.handset_up,false,'screen start never forges handset UP');
 assert.strictEqual(context.suppressPhoneAudio,false,'accepted logical start opens browser audio while handset stays DOWN');
 assert.strictEqual(fields['phone-microphone'].disabled,false);assert.match(fields['phone-instruction'].textContent,/Чтобы вернуться в меню, нажми стрелочку/);
 show(true,['end','skip_interview'],21,5,'exhibition_name_capture');assert.strictEqual(skip.hidden,false);
 const held=context.post('/stand/text',{text:'held'}),skipping=skip.onclick({detail:0});assert.strictEqual(requests.length,4);
 show(true,['end','skip_interview'],21,6,'exhibition_age_selection');requests[3].resolve({});await held;await tick();
 assert.strictEqual(requests.length,4,'skip rechecks exact current phase version at actual FIFO dispatch');await skipping;
 const acceptedSkip=skip.onclick({detail:0});assert.strictEqual(requests[4].body.state_version,6);requests[4].resolve({state:state(true,['end'],21,7,'root_menu')});await acceptedSkip;
 assert.strictEqual(skip.hidden,true);
 end.onkeydown({code:'Enter',repeat:false});show(true,['end'],22,1);const afterReplacement=stops;
 assert.strictEqual(context.suppressPhoneAudio,false,'accepted replacement owner must keep its new browser audio admission');
 await end.onclick({detail:0});assert.strictEqual(requests.length,5);assert.strictEqual(stops,afterReplacement,'stale activation cannot stop the next visit locally');
 // Even urgent cleanup can wait behind another urgent request: fence at dispatch.
 const reset=context.post('/stand/simulator/action',{action:'reset'}),oldEnd=end.onclick({detail:0});
 show(true,['end'],23,1);requests[5].resolve({});await reset;await tick();assert.strictEqual(requests.length,6,'old queued End cannot reach a new owner');await oldEnd;
 show(false,['start'],24);const denied=start.onclick({detail:0});unlock();await tick();requests[6].resolve({result:{error:{code:'runtime_unavailable',message:'Сервис пока недоступен.'}}});await denied;
 assert.strictEqual(fields['phone-error'].hidden,false);assert.match(fields['phone-error'].textContent,/недоступен/);assert.strictEqual(start.disabled,false,'failed start can be retried');
 const barrier=context.post('/stand/text',{text:'held start'}),staleStart=start.onclick({detail:0});unlock();await tick();
 show(false,['start'],25);requests[7].resolve({});await barrier;await tick();assert.strictEqual(requests.length,8,'stale queued start cannot reach the next owner');await staleStart;
 show(true,['end'],26);context.wsSnapshotReady=false;context.current.simulator.admission.input_ready=false;context.render(context.current);
 assert.strictEqual(end.disabled,false,'current-owner cleanup remains available without normal admission');
 const cleanup=end.onclick({detail:0});assert.strictEqual(requests[8].body.action,'end');requests[8].resolve({});await cleanup;
}
function menuCopy(){
 const {context,fields,snapshot}=snapshotFences();
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;context.current=null;
 context.document.querySelector=()=>null;context.buttonLegendSummary=()=>'';
 vm.runInContext(source.slice(source.indexOf('function updateGuide('),source.indexOf('function enqueuePCM(')),context);
 const hint='Выбери нужную кнопку 1–7. Ждать конца подсказки не нужно.';
 const nodes=['exhibition_menu_tutorial_intro','exhibition_menu_tutorial_prompt','exhibition_menu_tutorial_buttons','exhibition_menu_wave','exhibition_menu_repeat_prompt','exhibition_menu_repeat_listen','exhibition_menu_replay_buttons'];
 nodes.forEach((node,index)=>{
  const state=snapshot(13,index,true);state.session.node=node;state.simulator.session.node=node;state.canonical_state={mode:node};context.render(state);
  const expected=(node==='exhibition_menu_repeat_listen'?'Скажите «да» или «нет». ':'')+hint;
  assert.strictEqual(fields['phone-instruction'].textContent,expected,'tutorial fallback follows '+node);
  assert.strictEqual(fields['guide-text'].textContent,expected,'console guide follows '+node);
  state.simulator.prompt={text:'Текущая записанная реплика'};context.render(state);
  assert.strictEqual(fields['phone-instruction'].textContent,expected,'single-tap guidance stays visible with the active transcript');
  assert.strictEqual(fields['phone-prompt'].textContent,'Текущая записанная реплика','the existing transcript panel retains the recorded speech');
 });
 const ready=snapshot(13,20,true);ready.session.node='menu_ready';ready.simulator.session.node='menu_ready';ready.canonical_state={mode:'menu_ready'};context.render(ready);
 assert.strictEqual(fields['phone-instruction'].textContent,'Выберите кнопку на лапе');
 assert.strictEqual(fields['guide-text'].textContent,'Выберите действие кнопкой 1–7.');
}
function gameGuidance(){
 const {context,fields,snapshot}=snapshotFences();
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;context.current=null;
 let cursor=0;
 const show=(id,stage='playing',phase='playing',substate='')=>{
  const state=snapshot(13,++cursor,true);state.session.node=state.simulator.session.node='game_active';
  state.canonical_state={mode:'game_active',active_game_id:id,game_audio_stage:stage,game_phase:phase,substate,game_seven_action:id==='quiz' && phase==='playing' && stage==='playing'?'play':'hold'};
  context.render(state);return state;
 };
 const check=pattern=>{
  assert.match(fields['guide-text'].textContent,pattern);
  assert.strictEqual(fields['phone-instruction'].textContent,fields['guide-text'].textContent,'mounted phone shares game guidance');
 };
 for(const id of ['free_lights','quiz','repeat_pattern','odd_one_out','word_game']){
  show(id,'starting');check(/Дослушай Мишку/);
  show(id,'prompt');check(/Дослушай Мишку/);
  show(id,'playing','instruction');check(/Дослушай Мишку/);
  show(id,'playing','playing','game_exit_confirmation');check(/6 — продолжить игру. 7 — закончить игру./);
 }
 const silent=show('find_pair');
 silent.canonical_state.game_light_rules=true;
 silent.canonical_state.game_seven_action='back';
 silent.session.enabled_buttons=[1,2,3,4,7];
 silent.session.handset_up=false;
 silent.simulator.session.interaction_active=true;
 silent.simulator.prompt={text:'Старое меню'};
 context.render(silent);
 check(/Собери два огонька.*останется цифра.*нажми стрелочку/);
 silent.session.handset_up=true;
 silent.simulator.devices.handset.state='up';
 silent.simulator.devices.lighting={15:1,10:1};
 silent.lighting_effects={effect:'idle'};silent.simulator.journal_cursor=++cursor;
 context.render(silent);
 check(/Один есть.*оставшийся.*нажми стрелочку/);
 silent.canonical_state.active_game_id='press_together';
 silent.session.enabled_buttons=[1,2,3,4,7];
 silent.simulator.devices.lighting={14:1,15:1,13:1};
 silent.lighting_effects={effect:'breathing',phase:'press_together',breathing_base_elements:[14],breathing_elements:[13]};
 silent.simulator.journal_cursor=++cursor;
 context.render(silent);check(/Не отпускай кнопку с цифрой.*нажми стрелочку/);
 silent.lighting_effects.breathing_base_elements=[];silent.simulator.devices.lighting[15]=0;
 silent.simulator.journal_cursor=++cursor;
 context.render(silent);check(/Держи один огонёк.*появится цифра/);
 show('catch_light');check(/Нажми светящуюся кнопку/);
 show('find_pair');check(/две светящиеся кнопки по очереди/);
 show('press_together');check(/обе светящиеся кнопки вместе/);
 show('free_lights');check(/1–7.*удерживай стрелочку.*пока не загорятся все кнопки/);
 show('repeat_pattern','playing','demonstrate');check(/Посмотри.*Потом повтори/);
 show('repeat_pattern');check(/Повтори подсвеченные кнопки.*удерживай стрелочку.*пока не загорятся все кнопки/);
 show('odd_one_out');check(/подсвеченную кнопку.*удерживай стрелочку.*пока не загорятся все кнопки/);
 show('quiz');check(/подсвеченную кнопку.*ответа 7 коротко нажми и отпусти.*удерживай стрелочку.*пока не загорятся все кнопки/);
 show('quiz','playing','demonstrate');check(/подсвеченную кнопку.*удерживай стрелочку.*пока не загорятся все кнопки/);
 assert.doesNotMatch(fields['guide-text'].textContent,/7 —/,'quiz 7 may be an answer');
 for(const phase of ['pending','progress','ready']){
  const state=show('quiz','idle');state.canonical_state.game_exit_hold={phase,step:phase==='ready'?7:3};context.render(state);
  check(phase==='ready'?/Игра завершена.*Можно отпустить стрелочку/:/Удерживай стрелочку.*Огоньки заполняются/);
  state.simulator.prompt={text:'Теперь отпускай'};context.window.mishkaPhoneMedia();
  assert.strictEqual(fields['phone-instruction'].textContent,'Теперь отпускай','owned transcript keeps priority over hold guide');
 }
 const word=show('word_game');check(/Включи микрофон и назови слово/);
 context.micStarting=true;context.window.mishkaPhoneMedia();check(/Разреши микрофон/);
 context.micStarting=false;context.mic={};context.microphoneAccepting=()=>true;context.window.mishkaPhoneMedia();check(/Назови слово для игры/);
 context.microphoneAccepting=()=>false;context.window.mishkaPhoneMedia();check(/Дослушай Мишку.*Потом назови слово/);
 word.simulator.prompt={text:'Текущий вопрос Мишки'};context.window.mishkaPhoneMedia();
 assert.strictEqual(fields['phone-instruction'].textContent,'Текущий вопрос Мишки','active game transcript keeps priority');
}
async function onboardingGuidance(){
 const {context,fields,snapshot}=snapshotFences(),permissions=[];
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;context.current=null;
 const mediaContext={sampleRate:48000,destination:{},createMediaStreamSource:()=>({connect:()=>{},disconnect:()=>{}}),createScriptProcessor:()=>({connect:()=>{},disconnect:()=>{}}),createGain:()=>({gain:{},connect:()=>{},disconnect:()=>{}})};
 Object.assign(context,{micOwner:null,micGeneration:0,micInputGain:1,MIC_DUCK_GAIN:.063,MIC_DUCK_ATTACK:.75,MIC_DUCK_RELEASE:.35,
  unlockAudio:async()=>mediaContext,session:()=>fields.session.value,
  navigator:{mediaDevices:{getUserMedia:()=>new Promise((resolve,reject)=>permissions.push({resolve,reject}))}},
 });
 context.ws.send=()=>{};
 vm.runInContext(source.slice(source.indexOf('function bytesToB64('),source.indexOf("$('mic').onclick",source.indexOf('function bytesToB64('))),context);
 vm.runInContext(source.slice(source.indexOf('window.MishkaConsole =')),context);
 vm.runInContext(phone.slice(phone.indexOf('function mountPhone')),context);
 let cursor=0;
 const show=(node,up=true)=>{
  const state=snapshot(13,++cursor,up);state.session.node=node;state.simulator.session.node=node;state.canonical_state={mode:node};
  if(node==='wellbeing_check')state.canonical_state={...state.canonical_state,mode:node,support_question:'listen'};
  context.render(state);return state;
 };
 const assertHint=expected=>{
  assert.strictEqual(fields['phone-instruction'].textContent,expected);
  assert.strictEqual(fields['guide-text'].textContent,expected,'phone and console guide share the current instruction');
 };
 for(const [node,hint] of Object.entries({
  voice_welcome:'Сейчас Мишка поздоровается. Подожди немного.',
  exhibition_introduction:'Дослушай Мишку.',
  exhibition_name_question:'Имя можно пропустить: нажми любую кнопку.',
  exhibition_age_prompt:'Нажми свой возраст: 1–7.',
  exhibition_age_hint:'Нажми свой возраст: 1–7.',
  exhibition_age_selection:'Нажми цифру своего возраста (1–7). Можно включить микрофон или написать возраст в «Инструментах».',
  exhibition_age_complete:'Мишка завершает знакомство. Подожди немного.',
  exhibition_onboarding_complete:'Сейчас появится меню. Подожди немного.',
  fixed_story_playing:'Слушай сказку. 6 — пауза; чтобы выйти из сказки, нажми стрелочку.',
  story_pause_announcement:'Дослушай Мишку. Затем можно будет продолжить сказку.',
  story_paused:'6 — продолжить сказку; чтобы выйти из сказки, нажми стрелочку.',
  story_resume_announcement:'Дослушай Мишку. Сказка скоро продолжится.',
 })){
  const state=show(node);assertHint(hint);
  state.simulator.prompt={text:'Текущая записанная реплика'};context.render(state);
  assert.strictEqual(fields['phone-instruction'].textContent,'Текущая записанная реплика','valid-state transcript keeps priority');
 }
 const off='Назови имя или ответь Мишке. Любая кнопка пропустит имя.';
 const pending=off;
 const accepting='Назови имя или ответь Мишке. Любая кнопка пропустит имя.';
 const paused=off;
 const name=show('exhibition_name_capture');assertHint(off);
 const enable=fields['phone-microphone'].onclick();assertHint(pending);await tick();
 permissions.shift().resolve({getTracks:()=>[{stop:()=>{}}]});await enable;assertHint(accepting);
 name.simulator.microphone.eligible=false;context.syncMicAdmission();context.window.mishkaPhoneMedia();assertHint(paused);
 name.simulator.microphone.eligible=true;context.window.mishkaPhoneMedia();assertHint(accepting);
 name.simulator.prompt={text:'Имя в активной реплике'};context.window.mishkaPhoneMedia();
 assert.strictEqual(fields['phone-instruction'].textContent,'Имя в активной реплике');delete name.simulator.prompt;
 await fields['phone-microphone'].onclick();assertHint(off);
 const denied=fields['phone-microphone'].onclick();assertHint(pending);await tick();
 permissions.shift().reject(Object.assign(new Error('denied'),{name:'NotAllowedError'}));await denied;assertHint(off);
 assert.match(fields['phone-media-status'].textContent,/Доступ к микрофону запрещён/);
 const supportOff='Включи микрофон и расскажи, что случилось. Можно написать в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const supportPending='Разреши микрофон в окне браузера. Или напиши, что случилось, в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const supportAccepting='Расскажи, что случилось, или задай вопрос. Можно написать в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const supportPaused='Дослушай Мишку. Потом расскажи, что случилось, или напиши в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const support=show('support_intake');assertHint(supportOff);
 const supportUnavailable='Сейчас микрофон недоступен. Можно написать в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 support.simulator.microphone.eligible=false;context.render(support);assertHint(supportUnavailable);
 support.simulator.microphone.eligible=true;context.render(support);
 const supportEnable=fields['phone-microphone'].onclick();assertHint(supportPending);await tick();
 permissions.shift().resolve({getTracks:()=>[{stop:()=>{}}]});await supportEnable;assertHint(supportAccepting);
 support.simulator.microphone.eligible=false;context.window.mishkaPhoneMedia();assertHint(supportPaused);
 support.simulator.microphone.eligible=true;context.window.mishkaPhoneMedia();assertHint(supportAccepting);
 support.simulator.prompt={text:'Текущая реплика поддержки'};context.window.mishkaPhoneMedia();
 assert.strictEqual(fields['phone-instruction'].textContent,'Текущая реплика поддержки');
 delete support.simulator.prompt;await fields['phone-microphone'].onclick();assertHint(supportOff);
 const closed=show('session_closed');closed.session.state='ENDED';closed.simulator.prompt={text:'Старая реплика'};context.render(closed);
 assertHint('Сеанс завершён. Положи трубку, чтобы начать заново.');
 assert.strictEqual(fields['phone-handset'].disabled,false,'closed session still offers handset cleanup');
 show('session_closed',false);assert.strictEqual(fields['phone-instruction'].textContent,'Поднимите трубку');
 const profile=show('profile_ready',false);profile.session.state='STANDBY';profile.canonical_state={mode:'profile_ready'};context.render(profile);
 assert.strictEqual(fields['phone-instruction'].textContent,'Карта принята. Подними трубку, чтобы начать.');
 assert.strictEqual(fields['guide-text'].textContent,'Карта принята. Подними трубку, чтобы начать.');
 const menu=show('game_menu');
 menu.canonical_state={mode:'game_menu',scene_menu_descriptor:{scene:'game_menu',items:[{slot:1,title:'Огоньки'},{slot:5,title:'Игра в слова'}],buttons:[1,5,7]}};
 context.render(menu);assertHint('1 — Огоньки; 5 — Игра в слова; Чтобы вернуться, нажми стрелочку.');
 assert.doesNotMatch(fields['guide-text'].textContent,/5 — помощь/);
 show('wellbeing_check');assertHint('Расскажи, чем тебе помочь. Чтобы вернуться в меню, нажми стрелочку.');
 show('personal_story_generating');assertHint('Мишка готовит сказку. Подожди немного. Если ждать не хочется, нажми стрелочку для выхода.');
 show('personal_story_playing');assertHint('Слушай сказку. 6 — пауза; чтобы выйти из сказки, нажми стрелочку.');
 const pendingStory=show('story_paused');pendingStory.canonical_state={mode:'story_paused',personal_story_checkpoint_pending:true};context.render(pendingStory);
 assertHint('Сохраняем место в сказке. Подожди немного. Если продолжить не получилось, нажми стрелочку и выбери новую сказку.');
 show('safety_stop');assertHint('Позови взрослого рядом. Положи трубку, чтобы завершить разговор.');
 const dialogueOff='Включи микрофон и поговори с Мишкой. Можно написать в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const dialoguePending='Разреши микрофон в окне браузера. Или напиши Мишке в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const dialogueAccepting='Расскажи Мишке что-нибудь или задай вопрос. Можно написать в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const dialoguePaused='Дослушай Мишку. Потом расскажи что-нибудь или задай вопрос. Можно написать в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const dialogueUnavailable='Сейчас микрофон недоступен. Можно написать в «Инструментах». Чтобы вернуться в меню, нажми стрелочку.';
 const retry='Мишка не расслышал. Попробуй ещё раз. ';
 const dialogue=show('bear_dialogue');assertHint(dialogueOff);
 dialogue.simulator.prompt={text:'Давай поговорим. Я слушаю'};context.render(dialogue);
 assertHint(dialogueOff);
 assert.strictEqual(fields['phone-prompt'].textContent,'Давай поговорим. Я слушаю','recorded transcript stays available without hiding microphone/exit controls');
 delete dialogue.simulator.prompt;context.render(dialogue);
 dialogue.simulator.microphone.eligible=false;context.render(dialogue);assertHint(dialogueUnavailable);
 dialogue.simulator.microphone.eligible=true;context.render(dialogue);
 const talking=fields['phone-microphone'].onclick();assertHint(dialoguePending);await tick();
 permissions.shift().resolve({getTracks:()=>[{stop:()=>{}}]});await talking;assertHint(dialogueAccepting);
 dialogue.simulator.microphone.eligible=false;context.window.mishkaPhoneMedia();assertHint(dialoguePaused);
 assert.doesNotMatch(fields['phone-media-status'].textContent,/Мишка слушает/);
 dialogue.simulator.microphone.eligible=true;context.window.mishkaPhoneMedia();assertHint(dialogueAccepting);
 const completion=(reason,sessionId='stand',state=show('bear_dialogue'),audioStatus)=>context.ws.onmessage({data:JSON.stringify({type:'stand_state',state,audio_completion:sessionId===null
  ? {reason,audio_status:audioStatus,canonical_state:{mode:state.session.node,state_version:state.simulator.session.state_version,handset:'up'}}
  : {reason,audio_status:audioStatus,session_id:sessionId,pending:false}})});
 completion('audio_retry',null);assertHint(retry+dialogueAccepting);
 assert.match(fields['phone-media-status'].textContent,/Мишка не расслышал/,'retry is visible outside the microphone diagnostics');
 context.current.simulator.microphone.eligible=false;context.window.mishkaPhoneMedia();assertHint(retry+dialoguePaused);
 assert.doesNotMatch(fields['phone-media-status'].textContent,/Мишка слушает/,'retry never implies a paused microphone is accepting');
 context.current.simulator.microphone.eligible=true;context.window.mishkaPhoneMedia();assertHint(retry+dialogueAccepting);
 context.current.simulator.prompt={text:'Активная реплика Мишки'};context.window.mishkaPhoneMedia();
 assert.strictEqual(fields['phone-instruction'].textContent,'Активная реплика Мишки','retry never replaces an active transcript');
 assert.strictEqual(fields['guide-text'].textContent,retry+dialogueAccepting);
 completion('bounded_s2s_audio',null);assertHint(dialogueAccepting);
 const busy='Мишка пока занят. Можно нажать кнопку или попробовать ещё раз чуть позже. ';
 completion('audio_retry',null,show('bear_dialogue'),'stt_busy');assertHint(busy+dialogueAccepting);
 for(const id of ['phone-media-status','mic-state']){
  assert.match(fields[id].textContent,/Мишка пока занят/,'current busy is explicit on '+id);
  assert.doesNotMatch(fields[id].textContent,/не расслыш|не понял|не распозн/i);
 }
 completion('audio_retry','other-session',show('bear_dialogue'),'stt_busy');assertHint(busy+dialogueAccepting);
 completion('bounded_s2s_audio',null);assertHint(dialogueAccepting);
 assert.doesNotMatch(fields['phone-media-status'].textContent,/занят|не расслыш/,'successful current completion clears busy feedback');
 const successPaused=show('bear_dialogue');successPaused.simulator.microphone.eligible=false;
 completion('bounded_s2s_audio','stand',successPaused);assertHint(dialoguePaused);
 assert.doesNotMatch(fields['mic-state'].textContent,/слушает/,'successful response does not claim a paused microphone is listening');
 context.current.simulator.microphone.eligible=true;context.window.mishkaPhoneMedia();assertHint(dialogueAccepting);
 completion('audio_retry','other-session');assertHint(dialogueAccepting);
 const wrongVersion=show('bear_dialogue');context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:wrongVersion,audio_completion:{reason:'audio_retry',canonical_state:{mode:'bear_dialogue',state_version:99,handset:'up'}}})});assertHint(dialogueAccepting);
 context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:wrongVersion,audio_completion:{reason:'audio_retry'}})});assertHint(dialogueAccepting);
 const stale=snapshot(13,cursor-1,true);stale.session.node='bear_dialogue';
 completion('audio_retry','stand',stale);assertHint(dialogueAccepting);
 const socket=context.ws;context.ws={readyState:1,send:()=>{}};
 const oldSocketState=snapshot(13,++cursor,true);oldSocketState.session.node='bear_dialogue';
 socket.onmessage({data:JSON.stringify({type:'stand_state',state:oldSocketState,audio_completion:{reason:'audio_retry',session_id:'stand'}})});
 assertHint(dialogueAccepting);
 context.ws=socket;
 completion('audio_retry');assertHint(retry+dialogueAccepting);
 context.window.MishkaConsole.cleanup();assertHint(dialogueOff);
 assert.doesNotMatch(fields['phone-media-status'].textContent,/не расслышал/,'cleanup clears retry feedback');
 completion('audio_retry');assertHint(dialogueOff);
 context.suppressPhoneAudio=false;
 completion('audio_retry');assertHint(retry+dialogueOff);
 const next=show('bear_dialogue');next.simulator.session.session_id='new-session';context.render(next);assertHint(dialogueOff);
 context.suppressPhoneAudio=false;
 completion('audio_retry','new-session',next);assertHint(retry+dialogueOff);
 const newEpoch=show('bear_dialogue');newEpoch.simulator.epoch=14;newEpoch.simulator.session.session_id='new-session';context.render(newEpoch);assertHint(dialogueOff);
}
async function simulatorQueue(){
 const requests=[];let resolveFirst;const context=vm.createContext({AbortController,session:()=> 'display-only',recordLiveInput:()=>{},recordLiveResult:()=>{},showError:()=>{},current:null,
 fetchWithTimeout:(path,options)=>new Promise(resolve=>{requests.push({path,options,resolve:()=>resolve({})});}),
 });
 const start=source.indexOf('const MAX_PENDING_POSTS ='),end=source.indexOf('function recordLiveInput(',start);
 vm.runInContext(source.slice(start,end),context);
 const press=context.post('/stand/simulator/action',{action:'button',button_id:1,press:'press',epoch:2});
 const release=context.post('/stand/simulator/action',{action:'button',button_id:1,press:'release',epoch:2});
 assert(!JSON.parse(requests[0].options.body).session_id,'simulator payload contains no invented session field');
 const down=context.post('/stand/simulator/action',{action:'handset',state:'down',epoch:2});await tick();
 assert.strictEqual(await press,null);assert.strictEqual(await release,null);
 assert(requests[0].options.signal.aborted,'hangup cancels a stalled press immediately');
 assert.strictEqual(JSON.parse(requests[1].options.body).state,'down');requests[1].resolve();await down;
}
async function queuedAdmissionBoundaries(){
 for(const boundary of ['disconnect','stale-first-snapshot','dispatch']){
  const {context,fields,snapshot}=snapshotFences(),requests=[],results=[];
  context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;
  context.current=null;context.render(snapshot(0,100,true));
  context.recordLiveInput=()=>{};context.recordLiveResult=value=>results.push(value);
  context.AbortController=AbortController;context.session=()=> 'stand';
  context.fetchWithTimeout=(path,options)=>new Promise(resolve=>requests.push({path,options,resolve:()=>resolve({late:true})}));
  vm.runInContext(source.slice(source.indexOf('const MAX_PENDING_POSTS ='),source.indexOf('function recordLiveInput(')),context);
  const first=context.post('/stand/text',{text:'first'});
  const held=context.post('/stand/text',{text:'second'});
  const terminal=context.post('/stand/audio/lifecycle',{status:'finished'});
  assert.strictEqual(requests.length,1,'second input and terminal callback begin queued behind the first request');
  if(boundary==='disconnect') context.ws.onclose();
  else if(boundary==='stale-first-snapshot'){
   context.ws.readyState=3;context.connect();context.ws.onopen();
   context.ws.onmessage({data:JSON.stringify({type:'stand_state',state:snapshot(0,0,true)})});
   assert.strictEqual(context.wsReloadRequired,true,'same-epoch lower cursor requires reload instead of indefinite syncing');
   assert.strictEqual(fields.connection.textContent,'Обновите страницу');
   assert.match(fields['phone-instruction'].textContent,/Обновите страницу/);
   assert.strictEqual(context.current.simulator.journal_cursor,100,'restart detection preserves the old cursor fence');
   context.render(snapshot(0,101,true));
   assert.strictEqual(context.window.MishkaConsole.media().inputReady,false,'late old-process HTTP cannot unblock a cursor-reset connection');
  }else{
   // A dispatch-time loss of admission must be safe even without a close event.
   context.wsSnapshotReady=false;requests[0].resolve();
  }
  await tick();
  assert.strictEqual(await first,null,'the obsolete in-flight input settles without publishing its result');
  assert.strictEqual(await held,null,'held input settles as cancelled');
  assert.deepStrictEqual(requests.map(request=>request.path),['/stand/text','/stand/audio/lifecycle'],'no held input reaches fetch across the boundary; terminal cleanup still dispatches');
  requests[1].resolve();await terminal;await tick();
  const down=context.post('/stand/simulator/action',{action:'handset',state:'down'});
  assert.strictEqual(requests.length,3,'urgent hangup remains dispatchable after loss of admission');
  requests[2].resolve();await down;
  requests[0].resolve();await tick();
  assert.strictEqual(results.filter(value=>value?.late).length,2,'late cancelled input cannot publish a result; terminal and hangup each complete');
 }
}
async function legacyObserverFallback(){
 const {context}=snapshotFences(),requests=[],results=[];
 context.authBlocked=false;context.wsReloadRequired=false;context.wsSnapshotReady=true;
 context.current={session:{state:'ACTIVE',handset_up:true}};
 context.recordLiveInput=()=>{};context.recordLiveResult=value=>results.push(value.order);
 context.AbortController=AbortController;context.session=()=> 'legacy';
 context.fetchWithTimeout=(path,options)=>new Promise(resolve=>{
  const order=requests.length+1;requests.push({path,options,resolve:()=>resolve({order})});
 });
 vm.runInContext(source.slice(source.indexOf('const MAX_PENDING_POSTS ='),source.indexOf('function recordLiveInput(')),context);
 const first=context.post('/stand/text',{text:'first'}),second=context.post('/stand/text',{text:'second'});
 let secondSettled=false;second.then(()=>{secondSettled=true;});
 assert.strictEqual(requests.length,1);
 context.ws.onclose();await tick();
 assert.strictEqual(requests[0].options.signal.aborted,false,'legacy observer loss does not abort an active HTTP input');
 assert.strictEqual(secondSettled,false,'legacy queued HTTP input remains pending after observer loss');
 assert.strictEqual(requests.length,1,'legacy fallback retains FIFO order');
 requests[0].resolve();assert.strictEqual((await first).order,1);await tick();
 assert.strictEqual(requests.length,2,'queued legacy input dispatches after the first HTTP result');
 requests[1].resolve();assert.strictEqual((await second).order,2);
 assert.deepStrictEqual(results,[1,2],'both legacy HTTP results complete in order without a WebSocket');
}
(async()=>{modelKeyTravel();lightingProjection();serverInstanceRecovery();await browserLifecycle();await phoneLifecycle();if(hasFixedEdition)await phoneLifecycle(true);await readinessAdmissionRefresh();await gestures();await workbenchCancelledRelease();await latePermission();await microphoneWireFlow();await handsetGeneration();await panelSessionControls();menuCopy();gameGuidance();await onboardingGuidance();await simulatorQueue();await queuedAdmissionBoundaries();await legacyObserverFallback();console.log('remote phone key travel, lighting, BFCache/hidden lifecycle restore, readiness admission refresh, gestures, onboarding/dialogue/story guidance, scoped speech retry, menu copy, verified reconnect/reload admission, simulator queue cancellation, legacy HTTP fallback, handset cancellation, owned microphone pause/resume/flush and stale snapshot fences passed');})().catch(error=>{console.error(error);process.exitCode=1;});
