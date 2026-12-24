'use strict';
// The same read-only part of the production CADDiagram + KeyArtwork components.
// Geometry is loaded from the signed-in, local-only observer broker. The proprietary
// private display kit is not compiled into this repository.
(()=>{
const ids={1:[14,15],2:[13,12],3:[10,11],4:[9,8],5:[6,7],6:[3,2,4,5],7:[1,0,17,16]};
const host=document.querySelector('#deviceArt');let geom=null,previous='unknown',motion=null,movedAt=0,tryAt=0,loading=false;
const validPath=x=>typeof x==='string'&&x.length>0&&x.length<65537&&/^[MmLlHhVvCcSsQqTtAaZz0-9.,+\-\s]+$/.test(x);
function valid(g){return g?.schema===1&&['bed','receiver',...Array.from({length:7},(_,i)=>'key'+(i+1))].every(k=>validPath(g.paths?.[k]))&&Object.keys(ids).every(k=>{const a=g.keys?.[k];return a&&Array.isArray(a.bbox)&&a.bbox.length===4&&a.bbox.every(Number.isFinite)&&a.bbox[2]>0&&a.bbox[3]>0&&/^#[a-f0-9]{6}$/i.test(a.color)&&validPath(a.digit)&&(!a.emblem||validPath(a.emblem))})}
function bounds(path){const pairs=[...path.matchAll(/([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)/g)].map(m=>[+m[1],+m[2]]),xs=pairs.map(p=>p[0]),ys=pairs.map(p=>p[1]),left=Math.min(...xs),top=Math.min(...ys),w=Math.max(...xs)-left,h=Math.max(...ys)-top;return{x:left+w/2,y:top+h/2,w,h}}
function state(led,id){return id==null?'unknown':led?.[id]===0?'off':led?.[id]===1?'on':'unknown'}
const back='M810 650L835 633Q841 629 841 637V644H918Q925 644 925 651Q925 658 918 658H841V665Q841 673 835 669L810 653Q808 651 810 650Z';
function markup(d){
 const lights=d.usb?.lighting?.bound===true&&Array.isArray(d.led)?d.led:null,handset=d.handset==='up'||d.handset==='down'?d.handset:'unknown',pressed=Array.isArray(d.hid?.pressed)?d.hid.pressed:[];
 if(previous!==handset){motion=previous!=='unknown'&&handset!=='unknown'?handset:null;movedAt=performance.now();previous=handset}
 const move=motion&&performance.now()-movedAt<850?motion:null;
 let g='<svg class="cad-diagram key-map" viewBox="-69 -100 237 128" role="img" aria-label="Original clinical phone keypad; desired light commands and actual hook state"><g class="reference-paw" stroke-linejoin="round" fill-rule="evenodd"><path class="cad-bed" d="'+geom.paths.bed+'"/>';
 for(let k=1;k<=7;k++){
  const ref=geom.keys[k],outline=geom.paths['key'+k],p=bounds(outline),[x,y,w,h]=ref.bbox,[fill,digit,emblem,comp]=ids[k],fillState=state(lights,fill),clip='desk-keycap-'+k,t='translate('+(p.x-p.w/2)+' '+(p.y-p.h/2)+') scale('+(p.w/w)+' '+(p.h/h)+') translate('+(-x)+' '+(-y)+')';
  if(![p.x,p.y,p.w,p.h].every(Number.isFinite)||p.w<=0||p.h<=0)return null;
  const mark=(kind,id,path)=>path?'<path class="key-art-mark '+kind+'" d="'+path+'" fill-rule="evenodd" data-channel="'+id+'" data-state="'+state(lights,id)+'"/>':'';
  g+='<g class="key-art" data-key="'+k+'" data-fill="'+fillState+'" style="--key-tone:'+ref.color+'"><defs><clipPath id="'+clip+'"><path d="'+outline+'"/></clipPath></defs><path class="key-art-cap" data-channel="'+fill+'" data-state="'+fillState+'" d="'+outline+'"/><g clip-path="url(#'+clip+')"><g transform="'+t+'">'+mark('cad-numeral',digit,ref.digit)+mark('cad-glyph',emblem,ref.emblem)+(k===7?'<path class="key-backmark" d="'+back+'"/>':'')+'</g></g>'+(pressed.includes(k)?'<path class="art-selection" d="'+outline+'"/>':'')+(comp!=null?'<path class="art-comp" d="'+outline+'" data-channel="'+comp+'" data-state="'+state(lights,comp)+'"/>':'')+'</g>';
 }
 g+='</g><g class="receiver-module" transform="translate(113 -33) scale(.5)"><g class="receiver-motion" transform="translate(0 '+(handset==='unknown'?-6:handset==='up'?-32:9)+')"><path class="cad-handset" data-unknown="'+(handset==='unknown')+'" transform="translate(.66 109.1)" d="'+geom.paths.receiver+'"/></g>';
 if(move)g+='<g class="receiver-arrow" transform="'+(move==='up'?'translate(0 11)':'translate(0 -29) rotate(180)')+'"><path d="M0 10V-13m-8 8 8-8 8 8" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></g>';
 return g+'</g></svg>';
}
async function load(){if(loading||performance.now()<tryAt)return;loading=true;tryAt=performance.now()+15000;try{const r=await fetch('/device-geometry',{cache:'no-store',signal:AbortSignal.timeout(2500)});if(!r.ok)return;const d=await r.json();if(valid(d)){geom=d;window.refreshDevice(data())}}catch(e){}finally{loading=false}}
window.refreshDevice=d=>{if(geom){const svg=markup(d);host.innerHTML=svg??'<p class="missing">Schematic unavailable</p>'}else{host.innerHTML='<p class="missing">Private CAD kit unavailable</p>';load()}};
window.refreshDevice(data());
})();
