'use strict';
const $=s=>document.querySelector(s), $$=s=>Array.from(document.querySelectorAll(s));
const ENGINEERING_THEME_KEY='mishka.engineering.theme.v1';
let engineeringTheme='semantic';
try{if(localStorage.getItem(ENGINEERING_THEME_KEY)==='mono')engineeringTheme='mono'}catch{}
document.documentElement.dataset.engineeringTheme=engineeringTheme;
const tone=(key,fallback)=>getComputedStyle(document.documentElement).getPropertyValue('--'+key).trim()||fallback;
const C={base:tone('canvas','#080808'),dot:tone('dot','#1e1e1e'),grid:'#282828',sub:'#a5a5a5',soft:'#616161',paper:'#f7f7f7',green:'#e2e2e2',cold:'#a4a4a4',warn:'#f0b765',red:'#f58676'};
const ST=[['vad_decision','VAD','Speech end'],['stt_result','ASR','ASR result'],['llm_request','LLM','LLM request'],['llm_first_token','LLM','First token'],['spoken_validation_end','CHECK','Validation'],['tts_request','TTS','TTS request'],['first_audio_chunk','PCM','First buffer'],['playback_start','OUT','Host playback']];
const ROLES=['audio','hid','lighting','rfid'], LANE=['asr','llm','tts','pcm','play'], traceColors=()=>[tone('asr','#83b8cd'),tone('llm','#bca0db'),tone('tts','#e4bc82'),tone('pcm','#82c4aa'),tone('led','#e3c66e')];
let COLORS=traceColors();
const DOC=['Digit 7','Fill 7','Digit 6','Fill 6','Bear','Comp. 6','Fill 5','Digit 5','Digit 4','Fill 4','Fill 3','Digit 3','Digit 2','Fill 2','Fill 1','Digit 1','Comp. 7','Weather'];
const F='"Iosevka Term","Cascadia Mono",Consolas,"Liberation Mono",monospace';
let now=Date.now()/1000,view='map',win=0,held=false,src=null,received=0,lastSeq=null,hover=null,selection=null,front=[],timeline=[],edgeLog=[],prior={},hf=null,hprev=null,deskStatus='Connecting',frame=0,lastRefresh=0;
const ledHistory=[];const history={mic:[],clean:[],ref:[],cpu:[],ram:[],gpu:[],vram:[],rx:[],tx:[],compute:[],busy:[],copy:[],tasks:[],chunks:[]};let hfStamp=-1,netId=null,netSample=null;
let fastLatest=null,fastDisplay=null,fastSeen=0,fastReceived=0,fastOwner=null,fastOpened=0,fastPaintPending=false,fastHistoryAt=0,fastDetailAt=0,fastDetailTrust=null,fastRetry=null;
const FAST_STALE=850;
const n=x=>typeof x==='number'&&Number.isFinite(x), num=(x,u='',p=0)=>n(x)?x.toFixed(p)+u:'—',pretty=s=>typeof s==='string'?s.replaceAll('_',' '):'—', db=v=>n(v)?Math.max(-72,20*Math.log10(Math.max(1e-8,v))):null;
const esc=s=>String(s??'—').replace(/[<>&"']/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;',"'":'&#39;'}[c]));
function note(k,at=now){edgeLog.unshift([at,k]);edgeLog=edgeLog.slice(0,40)}
function push(k,v){const a=history[k];a.push(n(v)?v:null);if(a.length>160)a.shift()}
// The current physical state must never move backwards when the realtime
// lane closes while an older archive response is still available. Keep the
// archive/history, but expose unknown physical levels until a newer observation.
let hardwareFloor=null,hardwareClock=null,hardwareRecoveryAt=null;
// Device clocks arrive as ages at the producer sample. Rebase them on the
// selected source stamp, never on a repeated HTTP receipt. Do not mutate archive.
const USB_OBSERVATION_MAX=12,HID_READER_MAX=1,AUDIO_BEAT_MAX=2;
const validAge=v=>n(v)&&v>=0;
const aged=(v,elapsed)=>validAge(v)?v+elapsed:null;
// Actual raw-owner diagnostics are separate from legacy evdev observation.
// A one-shot control baseline is not an interrupt or current canonical hook.
const RAW_HID_STATES=['waiting_control','control_onhook_waiting_raw_interrupt','waiting_raw_onhook','raw_onhook_ready','actual_first_lift','admitted_raw_owner','fenced'];
const RAW_OWNER_OBSERVATION_MAX=.25; // actual RawOwner poll-gap bound, not packet liveness
function rawHidView(hid,elapsed=0,stale=false){
 const x=hid?.raw_transport;if(!x||typeof x!=='object'||Array.isArray(x))return null;
 const state=RAW_HID_STATES.includes(x.state)?x.state:null;
 const fact=k=>typeof x[k]==='boolean'?x[k]:null,count=k=>Number.isSafeInteger(x[k])&&x[k]>=0?x[k]:null;
 const out={state,owner_current:fact('owner_current'),control_onhook_verified:fact('control_onhook_verified'),interrupt_verified:fact('interrupt_verified'),standby_armed:fact('standby_armed'),report_count:count('report_count'),semantic_event_count:count('semantic_event_count'),last_report_age_s:validAge(x.last_report_age_s)&&x.last_report_age_s<=1e15?x.last_report_age_s+Math.max(0,elapsed):null};
 out.stale=stale||x.stale===true||elapsed>RAW_OWNER_OBSERVATION_MAX;
 if(out.report_count===0)out.last_report_age_s=null;
 if(state===null||out.stale){out.owner_current=out.control_onhook_verified=out.interrupt_verified=out.standby_armed=null}
 if(out.owner_current!==true||state==='fenced')for(const k of ['control_onhook_verified','interrupt_verified','standby_armed'])if(out[k]===true)out[k]=null;
 if(out.report_count===0||['waiting_control','control_onhook_waiting_raw_interrupt'].includes(state))if(out.interrupt_verified===true)out.interrupt_verified=null;
 return out;
}
function rawHidCurrent(raw){return !raw||(raw.state==='admitted_raw_owner'&&raw.owner_current===true&&raw.interrupt_verified===true&&!raw.stale)}
function rawHidReadout(hid){
 const x=rawHidView(hid);if(!x)return null;
 let line,color='warn';
 if(x.stale)line=x.state==='fenced'?'RAW last fenced · stale':'RAW sample stale';
 else if(x.state==='fenced'){line='RAW fenced';color='fault'}
 else if(hid?.level_status==='fault_cached'){line='RAW input fault';color='fault'}
 else if(x.owner_current!==true)line='RAW owner unverified';
 else if(x.state==='control_onhook_waiting_raw_interrupt'&&x.control_onhook_verified===true)line=x.standby_armed===true?'RAW armed · IRQ wait':'RAW ctrl baseline · IRQ wait';
 else if(x.state==='admitted_raw_owner'&&x.interrupt_verified===true){line='RAW IRQ verified · admitted';color='normal'}
 else if(x.state==='raw_onhook_ready'&&x.interrupt_verified===true)line='RAW onhook rpt · pending';
 else if(x.state==='actual_first_lift'&&x.interrupt_verified===true)line='RAW lift rpt · pending';
 else if(x.state==='waiting_raw_onhook')line=x.interrupt_verified===true?'RAW IRQ · wait onhook':'RAW wait onhook';
 else if(x.state==='waiting_control')line='RAW wait control';
 else line='RAW observation unknown';
 const owner=x.owner_current===true?'owner current':x.owner_current===false?'owner not current':'owner ?';
 const ctrl=x.control_onhook_verified===true?'ctrl baseline ↓': 'ctrl unverified';
 const detail=owner+' · '+ctrl;
 const recent=(x.stale?'last ':'')+'rpt '+num(x.report_count)+' · sem '+num(x.semantic_event_count)+' · '+num(x.last_report_age_s,'s',1);
 const title=line+'; '+detail+'; '+recent+'; last valid interrupt report age (not polling latency); one-shot control baseline is historical, not current hook; raw admission is not whole /ready.';
 return {line,detail,recent,title,color,state:x.state,owner_current:x.owner_current,stale:x.stale,approved:rawHidCurrent(x)};
}

function currentHidKeys(hid){
 if(!rawHidCurrent(rawHidView(hid)))return null;
 const keys=hid?.pressed;
 return hid?.level_status==='observed'&&hid.reader_alive===true&&validAge(hid.read_attempt_age_s)&&hid.read_attempt_age_s<=HID_READER_MAX&&Array.isArray(keys)&&keys.length<=7&&keys.every(k=>Number.isInteger(k)&&k>=1&&k<=7)?[...new Set(keys)]:null;
}
function identityView(d){
 const x=d?.identity||{},provider=['max_json','guest_only'].includes(x.provider)?x.provider:null;
 const fact=k=>provider!==null&&typeof x[k]==='boolean'?x[k]:null;
 return {provider,identity_ready:fact('identity_ready'),reader_ready:fact('reader_ready'),production_ready:fact('production_ready'),synthetic:fact('synthetic')};
}
function rfidPolicy(d){const provider=identityView(d).provider;return provider==='max_json'?'required':provider==='guest_only'?'optional':'unknown'}
function identityReadout(d){
 const x=identityView(d),mark=v=>v===true?'✓':v===false?'×':'?',truth=v=>v===true?'ready':v===false?'not ready':'unknown';
 if(x.provider==='guest_only')return {text:'guest only',title:'Identity provider guest_only; RFID optional for this configured guest profile. Not a whole clinical production verdict.',color:'normal'};
 const text='ID'+mark(x.identity_ready)+' R'+mark(x.reader_ready)+' P'+mark(x.production_ready)+(x.synthetic===true?' SIM':'');
 const title=(x.provider||'Identity provider unknown')+'; identity '+truth(x.identity_ready)+'; reader '+truth(x.reader_ready)+'; ID boundary production '+truth(x.production_ready)+(x.synthetic===true?'; synthetic identity evidence':x.synthetic===null?'; synthetic provenance unknown':'')+'; not whole clinical /ready';
 return {text,title,color:x.provider==='max_json'&&(x.identity_ready!==true||x.reader_ready!==true||x.production_ready!==true||x.synthetic!==false)?'warn':'normal'};
}
function ageHardware(candidate,elapsed){
 const usb=Object.fromEntries(Object.entries(candidate.usb||{}).map(([role,observation])=>{
  const x=observation||{},age=aged(x.age_s,elapsed),fresh=x.fresh===true&&age!==null&&age<=USB_OBSERVATION_MAX;
  return [role,{...x,age_s:age,fresh,bound:fresh?x.bound:null}];
 }));
 const old=candidate.hid||{},hid={...old,read_attempt_age_s:aged(old.read_attempt_age_s,elapsed),last_raw_edge:old.last_raw_edge?{...old.last_raw_edge,age_s:aged(old.last_raw_edge.age_s,elapsed)}:null};
 const raw=rawHidView(old,elapsed);if(raw)hid.raw_transport=raw;
 if(hid.level_status==='observed'&&(currentHidKeys(hid)===null||candidate.runtime==='physical'&&usb.hid?.bound!==true)){
  hid.level_status=hid.reader_alive===true&&validAge(hid.read_attempt_age_s)&&hid.read_attempt_age_s>HID_READER_MAX?'reader_stale':'unavailable';
  hid.pressed=null;
 }
 const capture={...(candidate.capture||{})};capture.heartbeat_s=aged(capture.heartbeat_s,elapsed);
 if(candidate.runtime==='physical'&&(usb.audio?.bound!==true||capture.heartbeat_s===null||capture.heartbeat_s>=AUDIO_BEAT_MAX)){
  capture.rms=capture.clean_rms=capture.ref_rms=capture.source=null;
 }
 const recovery=candidate.usb_host_recovery||{},attention=Object.fromEntries(Object.entries(recovery.attention||{}).map(([role,item])=>[role,{...(item||{}),age_s:aged(item?.age_s,elapsed)}]));
 const writer={...(candidate.writer||{})};if(usb.lighting?.bound!==true)writer.ready=null;
 return {...candidate,identity:identityView(candidate),usb,hid,capture,writer,handset:candidate.runtime==='physical'&&currentHidKeys(hid)===null?null:candidate.handset,
  usb_host_recovery:{...recovery,attention}};
}
function orderedHardware(candidate,stamp,receipt,wall=Date.now(),mono=performance.now()){
 if(hardwareClock&&Math.abs((wall-hardwareClock.wall)-(mono-hardwareClock.mono))>1000){
  // The host wall clock changed. Re-anchor only to a newly received, plausibly
  // current sample, not the old cached frame or a future timestamp.
  hardwareFloor=null;hardwareRecoveryAt=mono;
 }
 hardwareClock={wall,mono};
 if(!candidate||!Object.keys(candidate).length)return candidate||{};
 const age=n(stamp)?wall-stamp*1000:Infinity;
 const fresh=n(stamp)&&age>=-250&&age<=STALE_MS&&n(receipt)&&
   (hardwareRecoveryAt===null||receipt>=hardwareRecoveryAt);
 if(fresh&&(hardwareFloor===null||stamp>=hardwareFloor)){
  hardwareFloor=stamp;hardwareRecoveryAt=null;return ageHardware(candidate,Math.max(0,age/1000));
 }
 const usb=Object.fromEntries(Object.entries(candidate.usb||{}).map(([role,observation])=>[role,{...(observation||{}),fresh:false,bound:null}]));
 const raw=rawHidView(candidate.hid,Math.max(0,n(age)?age/1000:0),true);
 return {...candidate,hardwareAwaiting:true,boot:null,mode:null,handset:null,identity:identityView({}),usb_host_recovery:{},hid:{pressed:null,status:null,level_source:null,level_status:'unavailable',cached_pressed:null,reader_alive:null,read_attempt_age_s:null,last_raw_edge:null,...(raw?{raw_transport:raw}:{})},led:null,writer:{ready:null},capture:null,usb};
}
function data(){
 const base=src?.data||{},fast=fastDisplay;
 if(src?.fixture||src?.replay)return base;
 if(!fast||(n(base.sampled_unix)&&base.sampled_unix>fast.sampled_unix))return held?base:orderedHardware(base,base.sampled_unix,received);
 const merged={...base,...fast,identity:identityView(fast),pipeline:{...base.pipeline,...fast.pipeline},sampled_unix:base.sampled_unix??fast.sampled_unix};
 return held?merged:orderedHardware(merged,fast.sampled_unix,fastReceived);
}
function isDataLive(){return !!(src?.data||fastDisplay)}
function isFastLive(){return !!fastDisplay}
function fastEdgeAge(name){const p=fastDisplay?.pipeline,v=name?p?.boundary_ages_s?.[name]:p?.edge_age_s;return n(v)?v+(held?0:Math.max(0,performance.now()-fastReceived)/1000):null}
function ph(){return data().pipeline||{}}
function toggleHold(){held=!held;$('#pause').textContent=held?'▶':'Ⅱ';$('#pause').setAttribute('aria-pressed',String(held));$('#pause').setAttribute('aria-label',held?'Resume display':'Hold display');$('#pause').title=(held?'Resume display':'Hold display')+' (click or Enter when focused) · feed continues';if(!held){fastDisplay=fastLatest&&Date.now()-fastSeen<FAST_STALE?fastLatest:null;checkFreshness();if(latest)ingest(latest);else paintFast();poll(false,true)}if(window.refreshTopology)window.refreshTopology();stat()}
// The physical handset is a keyboard HID whose hook switch emits Space.
// A focused Windows engineering window must not convert those pulses into
// a display hold (including the native keyboard-click of a focused button).
const pauseButton=$('#pause');
pauseButton.onclick=toggleHold;
pauseButton.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.repeat)e.preventDefault()});
function ignoreHandsetSpace(e){
 if(e.key!==' '&&e.key!=='Spacebar'&&e.code!=='Space')return;
 const target=e.target;if(target?.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(target?.tagName||''))return;
 e.preventDefault(); // Enter remains deliberate button activation; handset Space cannot invoke theme, fullscreen, time-window or hold.
}
document.addEventListener('keydown',ignoreHandsetSpace,true);
document.addEventListener('keyup',ignoreHandsetSpace,true);
$('#full').onclick=()=>document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen().catch(()=>{});
// Presentation only: do not call ingest, updatePanels, poll, startFast, or
// refreshTopology (the latter records real counter deltas). CSS updates SVG
// colors, and the two canvases repaint their existing bounded observations.
const themeButton=$('#themeMode'),themeLabel=$('#themeModeLabel');
function syncThemeButton(){if(!themeButton)return;const mono=engineeringTheme==='mono';themeButton.setAttribute('aria-pressed',String(mono));themeButton.title=mono?'Switch to semantic color metrics':'Switch to monochrome metrics (physical key colors and warnings retained)';if(themeLabel)themeLabel.textContent=mono?'Mono':'Color'}
function changeEngineeringTheme(mode,persist=true){if(mode!=='mono'&&mode!=='semantic')return;engineeringTheme=mode;document.documentElement.dataset.engineeringTheme=mode;syncThemeButton();if(persist)try{localStorage.setItem(ENGINEERING_THEME_KEY,mode)}catch{}COLORS=traceColors();if(window.refreshTopologyTheme)window.refreshTopologyTheme();if(!document.hidden)redraw(true)}
syncThemeButton();if(themeButton)themeButton.onclick=()=>changeEngineeringTheme(engineeringTheme==='mono'?'semantic':'mono');
window.addEventListener('storage',e=>{if(e.key===ENGINEERING_THEME_KEY)changeEngineeringTheme(e.newValue==='mono'?'mono':'semantic',false)});
$$('[data-sec]').forEach(b=>b.onclick=()=>{win=+b.dataset.sec;$$('[data-sec]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));selection=null;redraw(true)});
document.addEventListener('keydown',e=>{if(/INPUT|TEXTAREA/.test(e.target.tagName)||e.ctrlKey||e.altKey||e.metaKey)return;
if(e.key.toLowerCase()==='f'&&!e.repeat)$('#full').click();if(e.key==='Escape'){selection=null;hover=null;redraw(true)}})
const cv=$('#scene'),cx=cv.getContext('2d',{alpha:false});
function mouse(e){let r=cv.getBoundingClientRect();return [e.clientX-r.left,e.clientY-r.top]}
cv.onpointermove=e=>{let [x,y]=mouse(e),best=null,limit=260;for(const p of front){let d=(p.x-x)**2+(p.y-y)**2;if(d<limit){best=p;limit=d}}hover=best;redraw()};cv.onpointerleave=()=>{hover=null;redraw()};cv.onclick=()=>{selection=selection===hover?.id?null:hover?.id;redraw()};cv.onkeydown=e=>{if(e.key==='ArrowRight'||e.key==='ArrowLeft'){if(!front.length)return;let i=front.findIndex(p=>p.id===selection);selection=front[(i+(e.key==='ArrowLeft'?-1:1)+front.length)%front.length].id;redraw();e.preventDefault()}}
function spark(arr,ceil,color,filled=false){let pts=[],seg=[],lo=0;arr=arr.slice(-80);let w=130,h=18;const flush=()=>{if(seg.length){if(filled&&seg.length>1)pts.push('<polygon fill="'+color+'" fill-opacity=".16" points="'+seg[0].split(',')[0]+',16 '+seg.join(' ')+' '+seg.at(-1).split(',')[0]+',16"/>');pts.push('<polyline fill="none" stroke="'+color+'" stroke-width="1.35" points="'+seg.join(' ')+'"/>')}seg=[]};arr.forEach((v,i)=>{if(!n(v)){flush();return}let x=w*(80-arr.length+i)/79,y=16-14*Math.min(1,Math.max(0,(v-lo)/(ceil-lo||1)));seg.push(x.toFixed(1)+','+y.toFixed(1));if(i===arr.length-1)pts.push('<circle cx="'+x+'" cy="'+y+'" r="1.6" fill="'+color+'"/>')});flush();return '<svg viewBox="0 0 132 18" preserveAspectRatio="none" aria-hidden="true"><path d="M0 16h130" stroke="#333333"/>'+pts.join('')+'</svg>'}
function line(lbl,c,val){return '<div class="measure"><span>'+esc(lbl)+'</span>'+c+'<strong>'+esc(val)+'</strong></div>'}
function layoutEventRows(){
 const e=$('#edges'),pane=e?.closest('.events'),bar=pane?.querySelector('.bar');if(!e||!pane||!bar)return;
 const row=e.querySelector('.edge');if(!row){e.style.height='auto';return}
 const available=pane.clientHeight-bar.getBoundingClientRect().height,style=getComputedStyle(e),padding=parseFloat(style.paddingTop)+parseFloat(style.paddingBottom),rh=row.getBoundingClientRect().height;
 if(!rh)return;const fit=Math.max(1,Math.floor((available-padding+0.01)/rh)),count=e.querySelectorAll('.edge').length;
 e.style.height=Math.min(available,padding+Math.min(fit,count)*rh)+'px';e.style.maxHeight='none';
 if(count>fit)e.setAttribute('aria-description',fit+' visible rows; scroll for '+(count-fit)+' earlier groups');else e.removeAttribute('aria-description');
 const total=ph().events_window;$('#nEdges').textContent=(n(total)?num(total)+' retained':edgeLog.length+' local')+(count>fit?' ↓':'');
}
function layoutNetworkRows(){
 const list=$('#ifaceRows'),meta=$('#netMeta'),summary=$('#netSummaryValues'),head=meta?.querySelector('.iface-heading'),first=list?.querySelector('.iface');if(!list||!meta||!summary||!head)return;
 if(!first){list.style.height='auto';$('#ifaceCount').textContent='IF';return}
 const avail=meta.clientHeight-summary.getBoundingClientRect().height-head.getBoundingClientRect().height,
 rowHeight=first.getBoundingClientRect().height,count=list.querySelectorAll('.iface').length;
 if(!rowHeight)return;
 const fit=Math.max(1,Math.floor((avail+.01)/rowHeight));list.style.height=Math.max(0,Math.min(count,fit)*rowHeight)+'px';
 $('#ifaceCount').textContent='IF '+count+(fit<count?' ↓':'');
 list.setAttribute('aria-description',Math.min(fit,count)+' visible interfaces; '+count+' observed in total. Scroll for remaining rows.');
}
function ss(a){return typeof a==='string'?a.slice(0,55):'—'}
function setHTML(el,value){if(el&&el.innerHTML!==value)el.innerHTML=value}
// Desired targets are not an optical reading. Missing bits are not OFF.
function lightCommandCount(led){if(!Array.isArray(led))return '—';const cells=led.slice(0,18),known=cells.filter(x=>x===0||x===1).length;
return known===18?cells.filter(x=>x===1).length+' / 18':known+'/18 known'}
function heldKeysLabel(d){const keys=currentHidKeys(d.hid);return keys===null?'Unknown':keys.length?keys.join(', '):'Released';}
const ATTENTION_REASONS={
 host_attached_guest_missing:['host only','Host attached; guest endpoint missing'],
 approved_role_unrecovered:['still missing','Approved role still unrecovered'],
 ambiguous_role_identity:['ambiguous','Role identity ambiguous'],
 unshared_role:['not shared','Role is not shared'],
 host_status_unavailable:['host unknown','Host status unavailable']
};
function hostAttention(recovery,role){
 const item=recovery?.attention?.[role],labels=Object.hasOwn(ATTENTION_REASONS,item?.reason)?ATTENTION_REASONS[item.reason]:null;
 if(!labels||!Number.isInteger(item.consecutive)||item.consecutive<3||item.consecutive>=2**31||item.required!==(role!=='rfid')||!validAge(item.age_s)||item.age_s>1e15)return null;
 return {short:labels[0],detail:labels[1]+'; '+(item.required?'required attach role':'non-core attach role')+'; '+item.consecutive+' observations; '+num(item.age_s,'s',1),required:item.required};
}
function rolePresentation(d,r){
 const x=d.usb?.[r]||{},stale=x.fresh===false&&validAge(x.age_s),up=x.bound===true&&x.fresh!==false&&x.observed==='present',
 missing=x.fresh!==false&&x.observed!=null&&x.observed!=='present',unbound=x.fresh!==false&&x.observed==='present'&&x.bound!==true,
 alert=hostAttention(d.usb_host_recovery,r);
 const guest=stale?'stale · '+num(x.age_s,'s'):up?'bound':unbound?'present · unbound':x.fresh===false?'unknown':missing?pretty(x.observed):'—';
 // Never replace a fresh guest binding or unknown/stale observation by a host outcome.
 const raw=r==='hid'?rawHidReadout(d.hid):null;
 const rawIssue=raw?(raw.color==='fault'?'fenced':raw.stale||raw.owner_current!==true?'unknown':'pending'):null;
 const label=alert&&!up&&!stale&&(missing||unbound)?alert.short:up&&raw&&!raw.approved?'bound · input '+rawIssue:guest;
 const color=up?(raw&&!raw.approved?(raw.color==='fault'?'down':'warn'):'up'):stale?'warn':missing&&(r!=='rfid'||rfidPolicy(d)==='required')?'down':unbound||alert||missing?'warn':'';
 const outcome=d.usb_host_recovery?.roles?.[r];const hostResult=['waiting','attached','already_attached','missing','ambiguous','not_shared','host_error'].includes(outcome)?'; Last host attach result: '+pretty(outcome):'';
 const title=(stale?'Historical observation: '+pretty(x.observed)+'; ':'')+'Guest '+guest+'; '+(validAge(x.age_s)?num(x.age_s,'s',1)+' ago':'observation age unavailable')+hostResult+(alert?'; '+alert.detail:'') +(r==='rfid'?'; identity policy '+rfidPolicy(d)+'; guest binding is separate from identity reader readiness':'')+(raw?'; '+raw.title:'');
 return {r,guest,label,color,title,alert,policy:r==='rfid'?rfidPolicy(d):null};
}
function updateHardware(d){
 $('#runtime').textContent=pretty(d.runtime);if(window.refreshDevice)window.refreshDevice(d);
 const identity=identityReadout(d);
 setHTML($('#devstate'),'<dt>Hook</dt><dd>'+esc(pretty(d.handset))+'</dd><dt title="Identity, reader, ID production boundary">Identity</dt><dd id="identityFacts" class="identity-'+identity.color+'" title="'+esc(identity.title)+'">'+esc(identity.text)+'</dd><dt>Held keys</dt><dd>'+esc(heldKeysLabel(d))+'</dd><dt>Light command</dt><dd>'+esc(lightCommandCount(d.led))+'</dd>');
 $('#hdrMode').textContent=pretty(d.mode);$('#hdrHook').textContent=d.handset==='up'?'HANDSET ↑':d.handset==='down'?'HANDSET ↓':'HANDSET —';
 const rawInput=rawHidView(d.hid),bootReadout=$('#hdrBoot');bootReadout.textContent=(rawInput?'CORE boot ':'WSL ')+pretty(d.boot);
 if(rawInput)bootReadout.title='Guest boot state, not whole clinical /ready. Raw interrupt qualification is shown separately.';else bootReadout.removeAttribute('title');
 const uptime=d.uptime_s;$('#uptime').textContent=n(uptime)?'UP '+Math.floor(uptime/3600)+'h '+Math.floor(uptime%3600/60)+'m':'UP —';
 const recovery=d.usb_host_recovery||{},rows=ROLES.map(r=>rolePresentation(d,r));
 setHTML($('#usb'),rows.map(({r,guest,label,color,title,alert,policy})=>'<div class="row" data-role="'+r+'" data-guest="'+esc(guest)+'" data-policy="'+(policy||'core')+'" title="'+esc(title)+'"><i class="'+color+'"></i><b>'+r.toUpperCase()+(r==='rfid'?(policy==='required'?' req':policy==='optional'?' opt':' ?'):'')+'</b><span'+(alert?' class="role-attention"':'')+'>'+esc(label)+'</span></div>').join(''));
 const required=rows.filter(x=>x.alert?.required).length,optional=rows.filter(x=>x.alert&&!x.alert.required).length;
 const summary=pretty(recovery.state)+(required?' · '+required+' req':optional?' · 1 RFID':'');
 const attachTitle='Host attach dispatcher: '+pretty(recovery.state)+(required||optional?'; '+required+' core attach / '+optional+' non-core attach role(s) require attention':'')+'; host attachment is not guest binding';
 setHTML($('#usbRecovery'),'<div class="row" title="'+esc(attachTitle)+'"><i class="'+(required?'warn':'')+'"></i><b>ATTACH</b><span>'+esc(summary)+'</span></div><div class="row"><i></i><b>ATTEMPT</b><span>'+esc(num(recovery.attempt)+(n(recovery.retry_in_s)?' / '+num(recovery.retry_in_s,'s'):'') )+'</span></div>');
}

function updateCapture(c){
$('#levels').innerHTML=[['IN','mic',c.rms],['AEC out','clean',c.clean_rms],['Reference','ref',c.ref_rms]].map(([l,k,v],i)=>line(l,spark(history[k].map(a=>n(a)?a+72:null),72,[tone('asr','#83b8cd'),tone('pcm','#82c4aa'),tone('tts','#e4bc82')][i],true),num(db(v),'',1))).join('');

}
function updateSpans(p){const t=p.times_ms||{};
$('#traceFlag').textContent=p.trace?pretty(p.outcome||p.trace):'No trace';const traceRows=[['ASR','asr'],['ASR queue','asr_queue'],['ASR call','asr_compute'],['Input safety','input_safety'],['First token','ttft'],['LLM dispatch','dispatch'],['Dispatch→token','token'],['JSON terminal','terminal'],['Validation','validation'],['TTS → PCM','ttfa'],['Host start','host_play']];
const wp={...(p.completed_window_ms?.intervals||{})};for(const [k,a,b] of [['asr',0,1],['ttft',2,3],['ttfa',5,6],['host_play',6,7]]){if(wp[k])continue;let vals=(p.routes||[]).filter(r=>r.active!==true&&r.outcome==='completed').flatMap(r=>n(r.points?.[a])&&n(r.points?.[b])&&r.points[a]>=r.points[b]?[(r.points[a]-r.points[b])*1000]:[]).sort((a,b)=>a-b);wp[k]={n:vals.length,p50:median(vals),p90:vals.length>=10?vals[Math.ceil(vals.length*.9)-1]:null}}$('#spans').innerHTML='<div class="ts-head"><span>ms</span><span>latest</span><span>p50</span><span>p90</span><span>n</span></div>'+traceRows.map(([label,key])=>{const a=wp[key]||{},value=t[key]??p.optional_ms?.[key],sample=n(a.n)?a.n:0;return '<div class="ts-row" title="'+esc((key==='host_play'?'First PCM buffer → host playback start marker (not write completion or acoustic latency)':label)+' measured elapsed milliseconds; sample count '+sample+(sample<10?'; p90 suppressed for n<10':''))+'"><span>'+esc(label)+'</span><b>'+esc(num(value))+'</b><span>'+esc(num(a.p50))+'</span><span>'+esc(sample>=10?num(a.p90):'—')+'</span><span>'+esc(n(a.n)?num(a.n):'—')+'</span></div>'}).join('');
}
function updateLights(d){const z=d.writer||{};
let led=Array.isArray(d.led)?d.led:[],dis=d.usb?.lighting?.bound!==true||d.usb?.lighting?.fresh===false||z.ready!==true;
$('#lamps').innerHTML=DOC.map((s,i)=>'<span title="'+esc(i+' '+s+': '+(led[i]===1?'command on':led[i]===0?'command off':'unknown'))+'"><i class="'+(led[i]===1?'lit ':led[i]!==0?'unknown ':'')+(dis?'unsent':'')+'"></i>'+String(i).padStart(2,'0')+'</span>').join('');
$('#writer').textContent=dis?(d.usb?.lighting?.fresh===false?'Link stale / unknown':d.usb?.lighting?.bound===true?(z.ready===false?'Writer unavailable':'Writer unknown'):'Link unavailable'):n(z.pending_batches)?num(z.pending_batches)+' queued':'Commands';

}
function updateLightHistory(){
const cols=48,rows=18,stepX=4,stepY=3,svg=[];for(let i=0;i<cols;i++){const cur=ledHistory[i-(cols-ledHistory.length)];if(i<cols-ledHistory.length)continue;
for(let ch=0;ch<rows;ch++){const val=cur?.values?.[ch],available=cur?.bound,fill=val===1?(available?'#e9e9e9':'#c7a46d'):val===0?(available?'#252525':'#514636'):'#181818';svg.push('<rect x="'+(i*stepX)+'" y="'+(ch*stepY)+'" width="3" height="2.1" fill="'+fill+'"/>')}}
$('#ledCount').textContent=ledHistory.length+' / '+cols;$('#ledHistory').innerHTML='<svg viewBox="0 0 192 54" preserveAspectRatio="none" role="img" aria-label="Recent desired LED channel history; amber unavailable transport, gaps unknown">'+svg.join('')+'</svg>';

}
function updateInference(p){const q=p.tasks||{};
$('#infer').innerHTML=[['last tok/s',num(p.gen_tok_s,'',1)],['last tokens',num(p.gen_tokens)],['tasks',num(q.active_tasks)],['queued chunks',num(q.queued_chunks)],['queued KiB',n(q.queued_bytes)?num(q.queued_bytes/1024,'',1):'—'],['PCM KiB',n(q.active_audio_bytes)?num(q.active_audio_bytes/1024,'',1):'—']].map(([l,v])=>'<span class="pill"><strong>'+esc(v)+'</strong>'+esc(l)+'</span>').join('');

 const m=p.llm||{},meta=$('#llmMeta');if(meta)setHTML(meta,[['Prompt',num(m.prompt_tokens)+' tok'],['Prefill',num(m.prompt_ms,'ms',1)],['Prefill rate',num(m.prompt_tok_s,' t/s',1)],['Decode',num(m.decode_ms,'ms',1)],['Model load',num(m.load_ms,'ms',1)],['Provider total',num(m.total_ms,'ms',1)]].map(([l,v])=>'<div class="qitem" title="Last completed provider report; not a current generation measurement"><span>'+esc(l)+'</span><b>'+esc(v)+'</b></div>').join(''));
}
function updatePhysical(d){const z=d.writer||{},c=d.capture||{},hid=d.hid||{};
 $('#physicalIo').innerHTML=[['HID press',num(hid.raw_presses)],['HID release',num(hid.raw_releases)],['LED batches',num(z.written_batches)],['LED errors',num(z.failed_batches)],['LED dropped',num(z.dropped_batches)],['Input errors',num(hid.errors)],['Mic frames',num(c.frames)],['Mic drops',num(c.drops)]].map(([l,v])=>cell(l,v)).join('');
 $('#captureMeta').innerHTML=[['Heartbeat',n(c.heartbeat_s)?num(c.heartbeat_s*1000,'ms'):'—'],['Source',pretty(c.source)]].map(([l,v])=>'<span>'+esc(l)+'</span><b>'+esc(v)+'</b>').join('');
}
function updatePlayback(d){
const play=d.playback_stream||{},age=play.age_s;$('.pcmTitle').textContent='PCM · last attempt'+(n(age)?' · '+num(age,'s',1)+' ago':'');$('.pcmTitle').title='Last attempt · completed: '+num(play.completed)+' · started: '+num(play.stream_started)+' · elapsed: '+num(play.stream_elapsed_ms,'ms')+' · requested: '+num(play.requested_latency_ms,'ms')+' · native I/O max dispatch: '+num(play.io_dispatch_max_ms,'ms',1)+' · operation: '+num(play.io_operation_max_ms,'ms',1)+' · resume: '+num(play.io_resume_max_ms,'ms',1)+' · host writes do not establish acoustic playback.';
$('#playbackMeta').innerHTML=[['Chunks',num(play.chunks_written)],['Underrun writes',num(play.underflow_writes)],['PCM samples',num(play.pcm_written_samples)],['Device samples',num(play.device_written_samples)],['Output latency',play.stream_started?num(play.actual_latency_ms,'ms',1):'—'],['Write max',num(play.io_write_max_ms,'ms',1)],['Producer max',num(play.producer_wait_max_ms,'ms',1)],['Sample rate',num(play.sample_rate_hz,'Hz')]].map(([l,v])=>'<div class="pcmItem" title="'+esc(l)+'"><span>'+esc(l)+'</span><b>'+esc(v)+'</b></div>').join('');
 return play;
}
function updatePanels(){const d=data(),p=ph(),c=d.capture||{},w=hf||{},g=(w.adapters||[]).find(a=>a.vendor===0x10de)||(w.adapters||[])[0]||{},valid=isDataLive();
updateHardware(d);
let pe=(Array.isArray(p.recent)&&p.recent.length>0?p.recent:Array.isArray(p.tail)?p.tail:[]).filter(e=>Array.isArray(e)&&n(e[1])).map(e=>[now-e[1],pretty(e[0])]);let recent=[...edgeLog,...pe].sort((a,b)=>b[0]-a[0]),runs=[];for(const [at,msg] of recent){let tail=runs.at(-1);if(tail&&msg===tail[1]&&Math.abs(tail[3]-at)<1.5){tail[2]++;tail[3]=at}else runs.push([at,msg,1,at])}
$('#edges').innerHTML=runs.slice(0,24).map(([time,msg,count])=>'<div class="edge"><time>'+esc(new Date(time*1000).toLocaleTimeString('en-GB',{hour12:false}))+'</time><span>'+esc(msg)+(count>1?' ×'+count:'')+'</span></div>').join('')||'<span class="missing">No changes observed.</span>';
layoutEventRows();updateCapture(c);
updateSpans(p);

$('#vitals').innerHTML=[['CPU','cpu',w.cpu,100,'%'],['GPU 3D','gpu',g.g3d,100,'%'],['GPU busy','busy',src?.gpu_busy,100,'%'],['Compute','compute',g.compute,100,'%'],['Copy','copy',g.copy,100,'%'],['VRAM','vram',n(g.dedicated_mib)?g.dedicated_mib/1024:null,n(g.capacity_mib)?g.capacity_mib/1024:Math.max(1,...history.vram.filter(n)),' GiB'],['RAM','ram',n(w.used_mib)?w.used_mib/1024:null,n(w.total_mib)?w.total_mib/1024:Math.max(1,...history.ram.filter(n)),' GiB']].map(([l,k,v,max,u])=>line(l,spark(history[k]||[],max,tone(k,C.cold),true),num(v,u,1))).join('');
const totals=p.counts||{},faults=d.http_failures_since_boot&&typeof d.http_failures_since_boot==='object'?Object.entries(d.http_failures_since_boot).filter(([k,v])=>n(v)&&v>0&&typeof k==='string'&&/^[a-z_]{1,40}$/.test(k)).slice(0,12):[];
 const counts=Object.entries(totals).filter(([k,v])=>n(v)&&v>=0).sort((a,b)=>b[1]-a[1]).slice(0,24),peak=Math.max(1,...counts.map(x=>x[1]));$('#counts').innerHTML=counts.map(([k,v])=>'<div class="count-meter" title="'+esc(k)+'"><span>'+esc(k.replaceAll('_',' '))+'</span><i style="width:'+(v===0?0:Math.max(1,Math.min(100,v/peak*100)))+'%"></i><b>'+esc(num(v))+'</b></div>').concat(faults.map(([k,v])=>'<div class="count-meter fault" title="HTTP failures since boot: '+esc(k)+'"><span>'+esc('HTTP '+k)+'</span><i></i><b>'+esc(num(v))+'</b></div>')).join('')||'<span class="missing">No retained events</span>';
 lower(d,w,g);instruments(d,p,w,g);if(window.refreshServiceLog)window.refreshServiceLog(src?.service_log);if(window.refreshTopology)window.refreshTopology();$('#source').textContent=src?.fixture?'Synthetic playback':src?.replay?'Observed stand samples':'Local · read only';$('#healthfoot').textContent=valid?(n(src?.seq)?'Sample '+src.seq:''):'Waiting for local server';stat()}
function feedLabel(s){return !s?.data?(s?.error||deskStatus):s.fixture?'Fixture feed':s.replay?'Sample replay':'Feed live'}
function stat(){let sample=held?latest:src,status=feedLabel(sample),missing=!sample?.data;
 const fastFresh=!!fastLatest&&Date.now()-fastSeen<FAST_STALE;
 // Keep independent sources distinguishable. A working realtime link cannot
 // restore missing historical/host samples, and vice versa.
 if(missing&&fastFresh&&status!=='Sign-in expired')status='Archive unavailable';
 $('#clock').textContent=new Date(n(src?.now)&&(src.fixture||src.replay)?src.now*1000:Date.now()).toLocaleString('en-GB',{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
 $('#state').textContent=held?'Display held · '+status:status;
 const fe=$('#fastState');if(fe){const waiting=!held&&data().hardwareAwaiting===true,good=fastFresh&&!waiting;const age=good?Date.now()-fastLatest.sampled_unix*1000:null;fe.textContent=src?.fixture||src?.replay?'':waiting?'Awaiting current hardware':good?(held?'Live feed · held':n(age)&&age>=-8&&age<1500?'Live '+Math.max(0,Math.round(age))+' ms':'Live stream'):missing?'Unavailable':'Slow fallback';fe.dataset.live=good?'true':'false';fe.title=waiting?'The available sample is older than the last hardware observation or its clock/age cannot be trusted. Current key, hook and light states are unknown until a current sample.':good?'Newest server snapshot age at display (same machine wall clock; not acoustic or physical latency)':missing?'Neither realtime nor archive sample is currently available.':'Realtime stream unavailable; full engineering samples continue independently.'}
 $('#state').title=held?'Display is frozen by choice; polling continues. Resume to apply the newest sample.':lastSampleAt?'Last distinct feed sample '+Math.max(0,Math.floor((Date.now()-lastSampleAt)/1000))+'s ago':'Waiting for actual feed';
 $('#onlineDot').classList.toggle('on',!held&&(!missing||fastFresh)&&!sample?.fixture&&!sample?.replay);
 $('#onlineDot').style.background=held||sample?.fixture||sample?.replay?'#dfa960':missing&&!fastFresh?'#f58676':'';
}
function ingest(s,render=true){received=performance.now();src=s;now=n(s.now)?s.now:Date.now()/1000;let d=data(),u=d.usb||{};if(s.seq!==lastSeq||s.seq==null){const state={feed:!!s.data,hook:d.handset??null,...Object.fromEntries(ROLES.map(r=>[r,u[r]?.fresh===false?(n(u[r]?.age_s)?'stale':'unknown'):u[r]?.observed==='present'?(u[r]?.bound===true?'bound':'present_unbound'):u[r]?.observed??null]))};for(const k in state){if(k in prior&&prior[k]!==state[k])note(k==='feed'?(state.feed?'Feed restored':'Feed lost'):k+' → '+pretty(state[k]))}prior=state;lastSeq=s.seq;
if(!fastDisplay||s.fixture||s.replay){push('tasks',d.pipeline?.tasks?.active_tasks);push('chunks',d.pipeline?.tasks?.queued_chunks);ledHistory.push(Array.isArray(d.led)?{at:now,values:d.led.slice(0,18),bound:d.usb?.lighting?.bound===true&&d.usb?.lighting?.fresh!==false&&d.writer?.ready===true}:null);if(ledHistory.length>48)ledHistory.shift();
for(const [k,v] of [['mic',d.capture?.rms],['clean',d.capture?.clean_rms],['ref',d.capture?.ref_rms]])push(k,db(v))}}
hf=s.host||null;if(hf&&(s.host_stamp==null||s.host_stamp!==hfStamp)){hfStamp=s.host_stamp;const g=(hf.adapters||[]).find(a=>a.vendor===0x10de)||(hf.adapters||[])[0]||{};const links=(hf.interfaces||[]).filter(a=>a.up&&n(a.rx_bps)&&n(a.tx_bps)).sort((a,b)=>(b.rx_bps+b.tx_bps)-(a.rx_bps+a.tx_bps)),net=links.find(a=>a.id===netId)||links[0]||{};netSample=net;
if(net.id!==netId){history.rx.length=0;history.tx.length=0;netId=net.id??null}
for(const [k,v] of Object.entries({cpu:hf.cpu,ram:n(hf.used_mib)?hf.used_mib/1024:null,gpu:g.g3d,compute:g.compute,copy:g.copy,vram:n(g.dedicated_mib)?g.dedicated_mib/1024:null,rx:net.rx_bps,tx:net.tx_bps,busy:s.gpu_busy}))push(k,v)}
else if(!hf&&hprev){for(const k of ['cpu','ram','gpu','compute','vram','rx','tx','busy','copy'])push(k,null);hfStamp=-1;netSample=null;netId=null}hprev=hf;
if(render){updatePanels();redraw(true)}}
// Transport ownership is distinct from a deliberate display hold. Keep one
// current request and explicitly retire stale requests after page suspension;
// an abandoned promise or late reply cannot block/overwrite the next frame.
const POLL_TIMEOUT=2400, STALE_MS=6500, HIDDEN_INTERVAL=4000;
let polling=false, pollOwner=null, nextPollAt=0, latest=null, lastSampleKey=null, lastSampleAt=0, lastReceiptAt=0;
function publishSample(sample){latest=sample;if(!held)ingest(sample);else stat()}
function loseFeed(reason){if(latest?.data||latest?.error!==reason)publishSample({now:Date.now()/1000,error:reason,data:null,host:null});else stat()}
function checkFreshness(){
 if(latest?.data&&!latest.fixture&&!latest.replay&&(Date.now()-lastSampleAt>STALE_MS||Date.now()-lastReceiptAt>STALE_MS))loseFeed('Feed stale');
 else stat();
}
function acceptSample(s){
 if(!s||typeof s!=='object'||Array.isArray(s)||(s.data!=null&&(typeof s.data!=='object'||Array.isArray(s.data))))throw Error('Feed unavailable');
 lastReceiptAt=Date.now();
 if(s.data&&!s.fixture&&!s.replay){
  const key=n(s.data.sampled_unix)?'source:'+s.data.sampled_unix:n(s.seq)?'broker:'+s.seq:null;
  if(key===null||key!==lastSampleKey){lastSampleKey=key;lastSampleAt=lastReceiptAt}
  if((n(s.snapshot_age_s)&&s.snapshot_age_s*1000>STALE_MS)||(n(s.data_age_s)&&s.data_age_s*1000>STALE_MS)||lastReceiptAt-lastSampleAt>STALE_MS){loseFeed('Feed stale');return}
 }
 publishSample(s);
}
function cancelPoll(){const old=pollOwner;if(!old)return;pollOwner=null;polling=false;old.controller.abort()}
async function poll(bootstrap=false,force=false){
 const at=Date.now();
 if(pollOwner){if(!force&&at-pollOwner.started<POLL_TIMEOUT+250)return;cancelPoll()}
 if(!force&&!bootstrap&&at<nextPollAt)return;
 const owner={controller:new AbortController(),started:at};pollOwner=owner;polling=true;
 nextPollAt=at+(document.hidden?HIDDEN_INTERVAL:680);
 let timer;
 const work=(async()=>{
   const r=await fetch('/snapshot',{cache:'no-store',signal:owner.controller.signal,headers:{'X-Desk-Client-Phase':bootstrap?'bootstrap':'follow','X-Desk-Client-Visibility':document.hidden?'hidden':'visible'}});
   if(!r.ok)throw Error(r.status===401?'Sign-in expired':'Feed unavailable');
   return await r.json();
 })();
 try{
   const timeout=new Promise((_,reject)=>{timer=setTimeout(()=>{owner.controller.abort();reject(Error('Feed timeout'))},POLL_TIMEOUT)});
   const s=await Promise.race([work,timeout]);
   if(pollOwner===owner)acceptSample(s);
 }catch(e){if(pollOwner===owner)loseFeed(e.message==='Sign-in expired'?e.message:'Feed offline')}
 finally{clearTimeout(timer);if(pollOwner===owner){pollOwner=null;polling=false}}
}
function wakeMonitor(){checkFreshness();if(!document.hidden)startFast(!fastLatest||Date.now()-fastSeen>=FAST_STALE);if(!(pollOwner&&lastReceiptAt===0&&Date.now()-pollOwner.started<POLL_TIMEOUT))poll(false,true);redraw()}
function queueFast(){if(!fastPaintPending&&!held&&!document.hidden){fastPaintPending=true;requestAnimationFrame(paintFast)}}
function paintFast(){
 fastPaintPending=false;if(held||document.hidden)return;
 fastDisplay=fastLatest&&Date.now()-fastSeen<FAST_STALE?fastLatest:null;
 const d=data(),p=ph(),c=d.capture||{},at=performance.now();
 const u=d.usb||{},frameTime=n(fastDisplay?.sampled_unix)?fastDisplay.sampled_unix:Date.now()/1000;
 if(fastDisplay){const state={feed:true,hook:d.handset??null,...Object.fromEntries(ROLES.map(r=>[r,u[r]?.fresh===false?(n(u[r]?.age_s)?'stale':'unknown'):u[r]?.observed==='present'?(u[r]?.bound===true?'bound':'present_unbound'):u[r]?.observed??null]))};for(const k in state){if(k in prior&&prior[k]!==state[k]){note(k==='feed'?'Feed restored':k+' → '+pretty(state[k]),frameTime)}}prior=state}
 updateHardware(d);updateLights(d); // actual key/hook/command state first
 if(at-fastHistoryAt>=100){fastHistoryAt=at;ledHistory.push(Array.isArray(d.led)?{at:Date.now()/1000,values:d.led.slice(0,18),bound:d.usb?.lighting?.bound===true&&d.usb?.lighting?.fresh!==false&&d.writer?.ready===true}:null);if(ledHistory.length>48)ledHistory.shift();
  for(const [k,v] of [['mic',c.rms],['clean',c.clean_rms],['ref',c.ref_rms]])push(k,db(v));push('tasks',p.tasks?.active_tasks);push('chunks',p.tasks?.queued_chunks);updateLightHistory();updateCapture(c);
 }
 const detailTrust=[d.hardwareAwaiting===true,d.hid?.level_status|| (Array.isArray(d.hid?.pressed)?'observed':'unknown'),d.usb?.hid?.bound===true].join(':');
 // A fault/unknown transition must update every physical representation on
 // this paint, not leave the old key readout visible during the detail throttle.
 if(detailTrust!==fastDetailTrust||at-fastDetailAt>=100){fastDetailTrust=detailTrust;fastDetailAt=at;updatePhysical(d);updatePlayback(d);updateInference(p);updateSpans(p);if(window.refreshTopology)window.refreshTopology();}
 stat();
}
function clearFast(){const changed=!!fastLatest||!!fastDisplay;fastLatest=null;fastSeen=0;if(changed&&!held)queueFast();else stat()}
function stopFast(){if(fastOwner){fastOwner.close();fastOwner=null}if(fastRetry){clearTimeout(fastRetry);fastRetry=null}clearFast()}
function startFast(force=false){
 if(document.hidden||typeof EventSource==='undefined'||src?.fixture||src?.replay)return;
 if(fastOwner&&!force)return;if(fastOwner)stopFast();clearTimeout(fastRetry);fastRetry=null;
 let owner;try{owner=new EventSource('/live')}catch(e){return}fastOwner=owner;fastOpened=Date.now();
 owner.onmessage=event=>{
  if(fastOwner!==owner)return;fastOpened=Date.now();let d;try{d=JSON.parse(event.data)}catch(e){clearFast();return}
  if(!d||d.live_error||d.schema!==1||!n(d.sampled_unix)||!n(d.live_seq)||!d.usb||!d.hid||!d.pipeline){clearFast();return}
  const age=Date.now()-d.sampled_unix*1000;if(age>FAST_STALE&&age<60000){clearFast();return}
  if(fastLatest&&d.sampled_unix<fastLatest.sampled_unix)return;
  fastLatest=d;fastSeen=Date.now();fastReceived=performance.now();if(!held)queueFast();else stat();
 };
 owner.onerror=()=>{if(fastOwner!==owner)return;owner.close();fastOwner=null;clearFast();fastRetry=setTimeout(()=>startFast(),900)};
}
let observationTrust=null;
function refreshObservationTrust(){
 if(held||document.hidden||src?.fixture||src?.replay)return;
 const d=data(),hid=d.hid||{},raw=rawHidView(hid),trust=[d.hardwareAwaiting===true,!!d.handset,hid.level_status,raw?.state,raw?.owner_current,raw?.interrupt_verified,raw?.standby_armed,raw?.stale,
  ...ROLES.map(r=>[d.usb?.[r]?.fresh,d.usb?.[r]?.bound].join(':')),
  d.writer?.ready,d.capture?.rms==null].join(':');
 if(trust!==observationTrust){observationTrust=trust;updateHardware(d);updateLights(d);updateCapture(d.capture||{});if(window.refreshTopology)window.refreshTopology()}
}
function refreshFast(){refreshObservationTrust();if(fastLatest&&Date.now()-fastSeen>=FAST_STALE){clearFast();if(!document.hidden)startFast(true)}else if(!document.hidden&&fastOwner&&!fastLatest&&Date.now()-fastOpened>2600)startFast(true);else if(!document.hidden&&!fastOwner&&!fastRetry)startFast()}
function text(x,y,s,color=C.sub,size=11,align='left',bold=false){cx.fillStyle=color;cx.font=(bold?'600 ':'')+size+'px '+F;cx.textAlign=align;cx.fillText(s,x,y);cx.textAlign='left'}
function path(points,col,w=1,dash=[]){if(points.length<2)return;cx.beginPath();cx.moveTo(...points[0]);points.slice(1).forEach(p=>cx.lineTo(...p));cx.strokeStyle=col;cx.lineWidth=w;cx.setLineDash(dash);cx.stroke();cx.setLineDash([])}
function rect(x,y,w,h,c){cx.fillStyle=c;cx.fillRect(x,y,w,h)}
function dot(x,y,r,c){cx.beginPath();cx.arc(x,y,r,0,Math.PI*2);cx.fillStyle=c;cx.fill()}
function curv(x,y,u,v,col,w=1){cx.beginPath();cx.moveTo(x,y);let mid=(u+x)/2;cx.bezierCurveTo(mid,y,mid,v,u,v);cx.strokeStyle=col;cx.lineWidth=w;cx.stroke()}
function tip(){let t=hover||front.find(p=>p.id===selection);$('#notice').hidden=!t;if(t)$('#notice').textContent=t.note}
function leg(items,end){let l=items.map(([a,c])=>'<span><i style="background:'+c+'"></i>'+esc(a)+'</span>').join('')+'<span class="end">'+esc(end)+'</span>';if($('#legend').innerHTML!==l)$('#legend').innerHTML=l}
function grid(w,h){for(let x=6;x<w;x+=12)for(let y=6;y<h;y+=12)rect(x,y,1,1,C.dot)}
function atlas(w,h){const d=data(),p=ph(),rows=Array.isArray(p.routes)?p.routes:[],left=w<620?57:100,right=w-12,top=22,bottom=Math.max(top+34,h-52),rowh=(bottom-top)/7,band=h-29;
const ts=n(src?.now)?src.now:Date.now()/1000;const aligned=win===0, pool=[];for(const row of rows){let a=row.points?.[0];if(!n(a))continue;for(const z of row.points)if(n(z)&&a>=z&&a-z<=60)pool.push(a-z)}
const cap=Math.min(60,Math.max(3,Math.ceil(Math.max(0,...pool)/2)*2));const anchor=ts;const xx=t=>left+(right-left)*(1-(anchor-t)/(win||20)),alignedX=(age,a)=>left+(right-left)*Math.log1p(Math.max(0,a-age)*3)/Math.log1p(cap*3),Y=i=>top+i*rowh;
for(let i=0;i<8;i++){const y=Y(i);path([[left,y],[right,y]],C.grid,1,[2,4]);text(0,y+3,w<620?ST[i][1]:ST[i][2],i===7?C.paper:C.sub,w<620?8:10);rect(left-4,y-2,3,3,C.soft)}
let ticks=aligned?[0,.1,.25,.5,1,2,4,8,16,32,60].filter(t=>t<cap).concat([cap]):[0,1,2,3,4,5,6];let prevX=-999;for(const i of ticks){let x=aligned?alignedX(0,i):left+(right-left)*i/6,lab=aligned?(i===0?'0':i<1?Math.round(i*1000)+' ms':i+' s'):i===6?'NOW':Math.round((i-6)*win/6)+'s';path([[x,top-12],[x,bottom+9]],'#232323',1);if(x-prevX>38||i===(aligned?cap:6)){text(x,12,lab,C.sub,10,x>right-2?'right':i===0?'left':'center');prevX=x}}
let validRows=0,latestId=null,cnt=0,hasProjected=Array.isArray(p.routes);
for(let ri=0;ri<rows.length;ri++){const row=rows[ri];if(!Array.isArray(row.points)||(aligned&&!n(row.points[0])))continue;const pts=row.points.map((age,i)=>n(age)&&age>=0?{x:aligned?(row.points[0]-age<0||row.points[0]-age>cap?-999:alignedX(age,row.points[0])):xx(ts-age),y:Y(i),age}:null);
if(!pts.some((q,i)=>q&&(!aligned||i>0)&&q.x>=left&&q.x<=right))continue;latestId=ri;validRows++}
cx.save();cx.beginPath();cx.rect(left-2,top-10,right-left+5,bottom-top+24);cx.clip();
// Kernel density of measured, linked segments. No random field: each dot requires at
// least one linked pair at this position. No curve/density across missing stages.
if(aligned&&w>360){const cw=4,ch=3, map=new Map(),dxs=[-3,-2,-1,0,1,2,3], weights=[.08,.22,.47,1,.47,.22,.08];
for(const row of rows){let a=row.points?.[0];if(!n(a))continue;
for(let j=1;j<ST.length;j++){let v=row.points[j-1],z=row.points[j];
if(!n(v)||!n(z)||a-v<0||a-z<0||a-z>cap||a-v>cap)continue;
const x1=alignedX(v,a),x2=alignedX(z,a),ya=Y(j-1),yb=Y(j),mid=(x2+x1)/2;
const steps=Math.max(2,Math.ceil(Math.max(Math.abs(x2-x1)/cw,Math.abs(yb-ya)/ch)));let prev='';
for(let q=0;q<=steps;q++){let t=q/steps,u=1-t,x=u*u*u*x1+3*u*u*t*mid+3*u*t*t*mid+t*t*t*x2,y=u*u*u*ya+3*u*u*t*ya+3*u*t*t*yb+t*t*t*yb;
const bx=Math.round((x-left)/cw),by=Math.round((y-top)/ch),id=bx+','+by;
if(id===prev)continue;prev=id;for(let k=0;k<dxs.length;k++){let col=bx+dxs[k];if(col<0)continue;const code=by*4096+col;map.set(code,(map.get(code)||0)+weights[k])}
}}}
for(const [code,value] of map){let by=Math.floor(code/4096),bx=code%4096;if(value<.12)continue;const intensity=Math.min(1,Math.log1p(value)/2.3),sz=.75+intensity*1.9;
cx.globalAlpha=.25+.63*intensity;rect(left+bx*cw-sz/2,top+by*ch-sz/2,sz,Math.min(1.7,sz),'#cacaca')}cx.globalAlpha=1}

for(let ri=0;ri<rows.length;ri++){const row=rows[ri];if(!Array.isArray(row.points)||(aligned&&!n(row.points[0])))continue;const current=row.active===true,latest=ri===latestId,hi=current||latest,pts=row.points.map((age,i)=>n(age)&&age>=0?{x:aligned?(row.points[0]-age<0||row.points[0]-age>cap?-999:alignedX(age,row.points[0])):xx(ts-age),y:Y(i),age}:null);
let col=hi?C.green:'#909090',link=hi?'#dfdfdf':aligned?'#626262':'#8f8f8f';let last=null,gap=false;
pts.forEach((pt,i)=>{if(!pt){gap=true;return}if(pt.x===-999){last=null;gap=true;return}if(last&&!gap)curv(last.x,last.y,pt.x,pt.y,link,hi?2:1.2);
if(last&&gap){cx.setLineDash([2,4]);curv(last.x,last.y,pt.x,pt.y,hi?'#686868':'#424242',1);cx.setLineDash([])}
if(pt.x>=left&&pt.x<=right){cnt++;if(hi){rect(pt.x-4,pt.y-4,8,8,C.base);cx.strokeStyle=col;cx.lineWidth=1;cx.strokeRect(pt.x-3.5,pt.y-3.5,7,7)}else dot(pt.x,pt.y,2.4,col);if(hi)rect(pt.x-1,pt.y-1,3,3,col);front.push({x:pt.x,y:pt.y,id:'t'+ri+'s'+i,note:ST[i][2]+' · '+num(pt.age,' s',2)+' ago · '+pretty(row.outcome)})}gap=false;last=pt})}
cx.restore();
// Independent events carry no turn identifier: show as unconnected density, never inferred links.
let ev=p.recent||[];if(!aligned&&Array.isArray(ev)){const stage={speech_end:0,input_completed:1,token_received:3,tts_started:5,audio_ready:6,playback_started:7,playback_finished:7},bins=new Map();
for(const e of ev){if(!Array.isArray(e)||!n(e[1])||!(e[0] in stage)||e[1]>win)continue;const j=stage[e[0]],b=Math.floor((xx(ts-e[1])-left)/4),k=j+':'+b;bins.set(k,(bins.get(k)||0)+1)}
for(const [k,v] of bins){let [j,b]=k.split(':').map(Number),x=left+b*4+1,y=Y(j);for(let z=0;z<Math.min(5,Math.ceil(Math.log2(v+1)));z++)rect(x,y+5+z*2.7,2,1.8,j===3?'#a7a7a7':'#7b7b7b')}}
text(0,band+6,w<620?'Events':'Event density',C.sub,10);const bins=p.activity||{};let bw=(right-left)/40;for(let i=0;i<40;i++){let y=band+1;for(let j=0;j<5;j++){let v=bins[LANE[j]]?.[i];if(n(v)&&v>0){const lum=Math.min(1,.17+Math.log2(v+1)*.19);cx.globalAlpha=lum;rect(left+i*bw,y,bw-1.1,2.4,COLORS[j]);cx.globalAlpha=1}else if(n(v))rect(left+i*bw,y,bw-1.1,2.4,'#1e1e1e');y+=3.1}}
text(left,h-2,'−20 s',C.sub,9);text(right,h-2,'now',C.sub,9,'right');
if(!validRows){text((left+right)/2,(top+bottom)/2,src?.data?'No measured turns':'No live timestamps',C.sub,11,'center')}
leg([['Newest',C.green],['Earlier','#909090'],['Gap','#6d6d6d']],[validRows+' turns',cnt+' marks',aligned?'aligned to speech end · log time':'wall clock'].join('  ·  '))}
function lower(d,w,g){const p=d.pipeline||{},z=d.writer||{},nics=(w.interfaces||[]).filter(n=>n.up),n0=hf?(netSample||{}):{},q=p.tasks||{};let max=Math.max(1024,...history.rx.filter(n),...history.tx.filter(n));
const rate=v=>!n(v)?'—':v>=1048576?(v/1048576).toFixed(1)+' MiB/s':v>=1024?(v/1024).toFixed(1)+' KiB/s':v.toFixed(0)+' B/s';
$('#netSummary').textContent=hf?(n(netId)?'IF '+netId+' · ':'')+nics.length+' links up':'No Windows sample';$('#net').innerHTML=[['RX','rx',n0.rx_bps],['TX','tx',n0.tx_bps]].map(([l,k,v])=>line(l,spark(history[k],max,tone(k,k==='rx'?'#82c4aa':'#83b8cd'),true),rate(v))).join('');updateLights(d);updateLightHistory();updateInference(p);
let peak=history.gpu.filter(n);$('#hostChip').textContent=g.name?ss(g.name).replace('NVIDIA GeForce ',''):'';$('#hostDetail').innerHTML=[['3D peak',peak.length?Math.max(...peak):null,'%'],['CPU peak',history.cpu.filter(n).length?Math.max(...history.cpu.filter(n)):null,'%']].map(([l,v,u])=>line(l,'<span></span>',num(v,u,1))).join('');}
function cell(label,value){return '<div class="statcell"><b>'+esc(value)+'</b><span>'+esc(label)+'</span></div>'}
function median(v){if(!v.length)return null;const a=v.slice().sort((x,y)=>x-y),i=Math.floor(a.length/2);return a.length%2?a[i]:(a[i-1]+a[i])/2}
function distribution(v){const bars=[],a=[0,0,0,0,0,0,0,0,0],limits=[20,50,100,250,500,1000,2000,5000];for(const x of v){let bin=limits.findIndex(k=>x<k);a[bin<0?8:bin]++}
const peak=Math.max(1,...a);a.forEach((v,i)=>{let h=v?Math.max(2,18*v/peak):0;bars.push('<rect x="'+(i*10.6+1)+'" y="'+(20-h)+'" width="9" height="'+h+'" fill="'+(i>=6?'#e9e9e9':'#adadad')+'"/>')});
return '<svg viewBox="0 0 96 24" preserveAspectRatio="none" aria-hidden="true"><path d="M0 20h96" stroke="#484848"/>'+bars.join('')+'</svg>'}
function ring(label,used,cap,color,series){let valid=n(used)&&n(cap)&&cap>0,ratio=valid?Math.max(0,Math.min(1,used/cap)):0,per=valid?Math.round(ratio*100)+'%':'—',arc=2*Math.PI*27;
const free=valid?Math.max(0,cap-used)/1024:null;return '<div class="capacity-ring"><svg viewBox="0 0 70 70" role="img" aria-label="'+esc(label+' '+per)+'"><circle cx="35" cy="35" r="27" stroke="#393939" stroke-width="4" fill="none"/>'+(valid?'<circle cx="35" cy="35" r="27" stroke="'+color+'" stroke-width="4" fill="none" transform="rotate(-90 35 35)" stroke-dasharray="'+(arc*ratio).toFixed(2)+' '+arc+'"/>':'')+'<text x="35" y="39" font-size="12" font-family="monospace" text-anchor="middle" fill="#f8f8f8">'+per+'</text></svg><span>'+esc(label+' '+(n(used)?(used/1024).toFixed(1):'—')+'/'+(n(cap)?(cap/1024).toFixed(0):'—')+' GiB')+'</span><span>'+esc(n(free)?num(free,' GiB free',1):'capacity unavailable')+'</span></div>'}
function instruments(d,p,w,g){
 const z=d.writer||{},c=d.capture||{},hid=d.hid||{},usb=d.usb||{},q=p.tasks||{};
 updatePhysical(d);
const routes0=Array.isArray(p.routes)?p.routes:[];$('#safetyMeta').innerHTML='<span title="Number of bounded retained turns rejected by score; an ASR confidence aggregate is unavailable">Low score rejects</span><b>'+esc(routes0.length?num(routes0.filter(a=>a.outcome==='stt_low_confidence').length):'—')+'</b>';
const play=updatePlayback(d);
const traces=(p.routes||[]).filter(r=>r.active!==true&&r.outcome==='completed');$('#dist').innerHTML=[['ASR',0,1],['LLM TTFT',2,3],['TTS PCM',5,6],['Host start',6,7]].map(([l,a,b])=>{
 let vals=traces.flatMap(r=>n(r.points?.[a])&&n(r.points?.[b])&&r.points[a]>=r.points[b]?[(r.points[a]-r.points[b])*1000]:[]),m=median(vals);
 return '<div class="distrow" title="'+esc((b===7&&a===6?'First PCM buffer → host playback start marker':l)+' · '+vals.length+' measured boundary pairs · fixed 0–20–50–100–250–500–1000–2000–5000–∞ ms bins · median '+num(m,'ms'))+'"><span class="lab">'+esc(l+' ['+vals.length+']')+'</span>'+(vals.length?distribution(vals):'<span class="no-bin">unmeasured</span>')+'<b>'+esc(num(m,'ms'))+'</b></div>'
 }).join('');$('#capacity').innerHTML=ring('RAM',w.used_mib,w.total_mib,tone('ram','#bca0db'))+ring('VRAM',g.dedicated_mib,g.capacity_mib,tone('vram','#e4bc82'));
 $('#queue').innerHTML=[['Tasks','tasks',q.active_tasks],['Chunks','chunks',q.queued_chunks]].map(([l,k,v])=>line(l,spark(history[k],Math.max(1,...history[k].filter(n)),C.green,true),num(v))).join('');
 const extra=document.querySelector('#queueMeta');if(extra)extra.innerHTML=[['Dispatch',num(play.io_dispatch_max_ms,'ms',1)],['Operation',num(play.io_operation_max_ms,'ms',1)],['Resume',num(play.io_resume_max_ms,'ms',1)],['Elapsed',num(play.stream_elapsed_ms,'ms')]].map(([l,v])=>'<div class="qitem"><span>'+esc(l)+'</span><b>'+esc(v)+'</b></div>').join('');
 const ifs=Array.isArray(w.interfaces)?w.interfaces:[],netKnown=w.net_known===true;
 const stat=(l,v)=>'<div class="netStat"><b>'+esc(v)+'</b><span>'+esc(l)+'</span></div>';
 $('#netSummaryValues').innerHTML=stat('Active links'+(netKnown||ifs.length?' / '+ifs.length:''),netKnown||ifs.length?num(ifs.filter(a=>a.up===true).length):'—')+stat('Counter',netKnown?'native':w.net_known===false?'unavailable':'—');
 const target=$('#ifaceRows'),valid=ifs.filter(a=>a&&n(a.id)).slice(0,32),previousScroll=target.scrollTop;
 target.innerHTML=valid.map(a=>'<div class="iface" data-selected="'+(a.id===netId)+'"><span>IF '+esc(num(a.id))+'</span><span>'+esc(a.up===true?'up':a.up===false?'down':'—')+'</span><span>'+esc(n(a.rx_bps)?num(a.rx_bps/1024,'',1):'—')+'</span><span>'+esc(n(a.tx_bps)?num(a.tx_bps/1024,'',1):'—')+'</span></div>').join('')||'<span class="missing">No interface sample</span>';
 target.scrollTop=previousScroll;layoutNetworkRows();

}
function redraw(reset=false){if(!cv.isConnected)return;front=[];const b=cv.getBoundingClientRect(),width=Math.round(b.width),h=Math.round(b.height),ratio=Math.min(2,window.devicePixelRatio||1);if(width<10||h<10)return;
if(cv.width!==Math.round(width*ratio)||cv.height!==Math.round(h*ratio)){cv.width=Math.round(width*ratio);cv.height=Math.round(h*ratio)}
cx.setTransform(ratio,0,0,ratio,0,0);rect(0,0,width,h,C.base);grid(width,h);atlas(width,h);tip()}
new ResizeObserver(()=>redraw()).observe(cv);new ResizeObserver(layoutEventRows).observe($('.events'));new ResizeObserver(layoutNetworkRows).observe($('.net'));
document.addEventListener('visibilitychange',()=>{if(!document.hidden)wakeMonitor();else{stopFast();nextPollAt=0;poll()}});
window.addEventListener('focus',wakeMonitor);window.addEventListener('pageshow',e=>{if(e.persisted)wakeMonitor()});
window.addEventListener('online',wakeMonitor);document.addEventListener('resume',wakeMonitor);
document.addEventListener('freeze',()=>{cancelPoll();stopFast()});window.addEventListener('pagehide',()=>{cancelPoll();stopFast()});
// Background browsers may throttle or freeze timers. Never claim that hidden
// collection is guaranteed: on resume invalidate stale data before a fresh GET.
setInterval(()=>{checkFreshness();poll()},750);setInterval(refreshFast,200);
poll(true);startFast();
