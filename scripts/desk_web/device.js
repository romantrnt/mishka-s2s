'use strict';
// The same read-only part of the production CADDiagram + KeyArtwork components.
// Geometry is loaded from the signed-in, local-only observer broker. The proprietary
// private display kit is not compiled into this repository.
(()=>{
const ids={1:[14,15],2:[13,12],3:[10,11],4:[9,8],5:[6,7],6:[3,2,4,5],7:[1,0,17,16]};
const host=document.querySelector('#deviceArt');let geom=null,previous='unknown',motion=null,movedAt=0,tryAt=0,loading=null,signature=null;
const validPath=x=>typeof x==='string'&&x.length>0&&x.length<65537&&/^[MmLlHhVvCcSsQqTtAaZz0-9.,+\-\s]+$/.test(x);
function valid(g){return g?.schema===1&&['bed','receiver',...Array.from({length:7},(_,i)=>'key'+(i+1))].every(k=>validPath(g.paths?.[k]))&&Object.keys(ids).every(k=>{const a=g.keys?.[k];return a&&Array.isArray(a.bbox)&&a.bbox.length===4&&a.bbox.every(Number.isFinite)&&a.bbox[2]>0&&a.bbox[3]>0&&/^#[a-f0-9]{6}$/i.test(a.color)&&validPath(a.digit)&&(!a.emblem||validPath(a.emblem))})}
function bounds(path){const pairs=[...path.matchAll(/([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)/g)].map(m=>[+m[1],+m[2]]),xs=pairs.map(p=>p[0]),ys=pairs.map(p=>p[1]),left=Math.min(...xs),top=Math.min(...ys),w=Math.max(...xs)-left,h=Math.max(...ys)-top;return{x:left+w/2,y:top+h/2,w,h}}
function state(led,id){return id==null?'unknown':led?.[id]===0?'off':led?.[id]===1?'on':'unknown'}
function keyObservation(hid={}){
 hid=hid||{};
 const clean=v=>Array.isArray(v)&&v.length<=7&&v.every(k=>Number.isInteger(k)&&k>=1&&k<=7)?[...new Set(v)]:null;
 const level=['observed','fault_cached','reader_stale','unavailable'].includes(hid.level_status)?hid.level_status:'legacy';
 const raw=typeof rawHidReadout==='function'?rawHidReadout(hid):null;
 const active=(!raw||raw.approved)&&level==='observed'&&hid.reader_alive===true&&typeof hid.read_attempt_age_s==='number'&&hid.read_attempt_age_s>=0&&hid.read_attempt_age_s<=1?clean(hid.pressed):null, history=active===null?clean(level==='legacy'?hid.pressed:hid.cached_pressed):null;
 const status=active!==null?'observed':level==='fault_cached'?'fault_cached':level==='reader_stale'?'reader_stale':'unavailable';
 const list=v=>v===null?'?':v.join(' ')||'none';
 const line=status==='observed'?'HID obs · '+list(active):({fault_cached:'HID FAULT',reader_stale:'HID STALLED',unavailable:'HID unknown'}[status]+' · '+(history===null?'key ?':'last '+list(history)));
 const age=v=>typeof v==='number'&&Number.isFinite(v)&&v>=0?v.toFixed(1)+'s':'?';
 const reader=hid.reader_alive===true?'alive':hid.reader_alive===false?'dead':'?';
 const edge=hid.last_raw_edge||{},kind=['press','release','repeat'].includes(edge.kind)?edge.kind:null;
 const control=edge.control==='handset'?'hook':edge.control==='button'&&Number.isInteger(edge.button_id)&&edge.button_id>=1&&edge.button_id<=7?'key '+edge.button_id:null;
 const recent=kind&&control?'last '+control+' '+kind+' '+age(edge.age_s):'last raw ?';
 const detail='reader '+reader+' · read '+age(hid.read_attempt_age_s),title=line+'; '+detail+'; '+recent+'; last observed HID, not physical level polling';
 if(raw)return {active:active||[],history:history||[],status:raw.color==='fault'?'fault_cached':raw.color==='normal'&&active!==null?'observed':'unavailable',line:raw.line,detail:raw.detail,recent:raw.recent,title:raw.title+'; '+line};
 return {active:active||[],history:history||[],status,line,detail,recent,title};
}
function observationMarkup(v){return '<div class="hid-observation" data-status="'+v.status+'" title="'+v.title+'"><span>'+v.line+'</span><small class="hid-reader">'+v.detail+'</small><small class="hid-edge">'+v.recent+'</small></div>'}
const back='M810 650L835 633Q841 629 841 637V644H918Q925 644 925 651Q925 658 918 658H841V665Q841 673 835 669L810 653Q808 651 810 650Z';
function markup(d){
 const lights=d.usb?.lighting?.bound===true&&d.usb?.lighting?.fresh!==false&&d.writer?.ready===true&&Array.isArray(d.led)?d.led:null,handset=d.handset==='up'||d.handset==='down'?d.handset:'unknown',level=keyObservation(d.hid);
 if(previous!==handset){motion=previous!=='unknown'&&handset!=='unknown'?handset:null;movedAt=performance.now();previous=handset}
 const move=!window.matchMedia('(prefers-reduced-motion: reduce)').matches&&motion&&performance.now()-movedAt<850?motion:null;
 let g='<svg class="cad-diagram key-map" viewBox="-69 -100 237 128" role="img" aria-label="Original clinical phone keypad; desired light commands, canonical hook and last observed HID keys"><g class="reference-paw" stroke-linejoin="round" fill-rule="evenodd"><path class="cad-bed" d="'+geom.paths.bed+'"/>';
 for(let k=1;k<=7;k++){
  const ref=geom.keys[k],outline=geom.paths['key'+k],p=bounds(outline),[x,y,w,h]=ref.bbox,[fill,digit,emblem,comp]=ids[k],fillState=state(lights,fill),clip='desk-keycap-'+k,t='translate('+(p.x-p.w/2)+' '+(p.y-p.h/2)+') scale('+(p.w/w)+' '+(p.h/h)+') translate('+(-x)+' '+(-y)+')';
  if(![p.x,p.y,p.w,p.h].every(Number.isFinite)||p.w<=0||p.h<=0)return null;
  const mark=(kind,id,path)=>path?'<path class="key-art-mark '+kind+'" d="'+path+'" fill-rule="evenodd" data-channel="'+id+'" data-state="'+state(lights,id)+'"/>':'';
  g+='<g class="key-art" data-key="'+k+'" data-fill="'+fillState+'" style="--key-tone:'+ref.color+'"><defs><clipPath id="'+clip+'"><path d="'+outline+'"/></clipPath></defs><path class="key-art-cap" data-channel="'+fill+'" data-state="'+fillState+'" d="'+outline+'"/><g clip-path="url(#'+clip+')"><g transform="'+t+'">'+mark('cad-numeral',digit,ref.digit)+mark('cad-glyph',emblem,ref.emblem)+(k===7?'<path class="key-backmark" d="'+back+'"/>':'')+'</g></g>'+(level.active.includes(k)?'<path class="art-selection" d="'+outline+'"><title>Key '+k+' last observed down, reader active</title></path>':level.history.includes(k)?'<path class="art-history" d="'+outline+'"><title>Key '+k+' historically observed down; current unknown</title></path>':'')+(comp!=null?'<path class="art-comp" d="'+outline+'" data-channel="'+comp+'" data-state="'+state(lights,comp)+'"/>':'')+'</g>';
 }
 g+='</g><g class="receiver-module" transform="translate(113 -33) scale(.5)"><g class="receiver-motion" transform="translate(0 '+(handset==='unknown'?-6:handset==='up'?-32:9)+')"><path class="cad-handset" data-unknown="'+(handset==='unknown')+'" transform="translate(.66 109.1)" d="'+geom.paths.receiver+'"/></g>';
 if(move)g+='<g class="receiver-arrow" transform="'+(move==='up'?'translate(0 11)':'translate(0 -29) rotate(180)')+'"><path d="M0 10V-13m-8 8 8-8 8 8" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></g>';
 return g+'</g></svg>';
}
async function load(){
 const now=Date.now();if(loading&&now-loading.started<2800)return;
 if(loading){loading.controller.abort();loading=null;tryAt=0}
 if(now<tryAt)return;
 const owner={started:now,controller:new AbortController()};loading=owner;tryAt=now+15000;
 let timer;
 const request=(async()=>{const r=await fetch('/device-geometry',{cache:'no-store',signal:owner.controller.signal});return r.ok?await r.json():null})();
 try{const timeout=new Promise(resolve=>{timer=setTimeout(()=>{owner.controller.abort();resolve(null)},2500)});const d=await Promise.race([request,timeout]);if(loading===owner&&valid(d)){geom=d;window.refreshDevice(data())}}
 catch(e){}finally{clearTimeout(timer);if(loading===owner)loading=null}
}
function wakeGeometry(){if(geom)return;if(loading){loading.controller.abort();loading=null}tryAt=0;load()}
window.addEventListener('pageshow',e=>{if(e.persisted)wakeGeometry()});document.addEventListener('resume',wakeGeometry);
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!geom&&Date.now()>=tryAt)wakeGeometry()});
window.refreshDevice=d=>{const level=keyObservation(d.hid);if(geom){
 // Only schematic-affecting data rebuilds SVG, not advancing edge/read ages.
 const moving=motion&&performance.now()-movedAt<850, sig=JSON.stringify([d.handset,level.active,level.history,d.usb?.lighting?.bound,d.usb?.lighting?.fresh,d.writer?.ready,d.led,moving,window.matchMedia('(prefers-reduced-motion: reduce)').matches]);
 if(sig!==signature){const svg=markup(d);host.innerHTML=(svg??'<p class="missing">Schematic unavailable</p>')+observationMarkup(level);
 signature=JSON.stringify([d.handset,level.active,level.history,d.usb?.lighting?.bound,d.usb?.lighting?.fresh,d.writer?.ready,d.led,motion&&performance.now()-movedAt<850,window.matchMedia('(prefers-reduced-motion: reduce)').matches]);}
 }else{if(!host.querySelector('.missing'))host.innerHTML='<p class="missing">Private CAD kit unavailable</p>'+observationMarkup(level);load()}
 const label=host.querySelector('.hid-observation');if(label&&label.title!==level.title){label.dataset.status=level.status;label.title=level.title;label.querySelector('span').textContent=level.line;label.querySelector('.hid-reader').textContent=level.detail;label.querySelector('.hid-edge').textContent=level.recent;}
};
window.refreshDevice(data());
})();
