'use strict';
// The geometry is a stable physical/logical topology; only observations produce impulses.
// Hue identifies a physical quantity or measured stage; brightness/shape indicate evidence/freshness.
(()=>{
const c=document.querySelector('#topology'), g=c.getContext('2d',{alpha:false}), label=document.querySelector('#topoTip');
const token=(name,fallback)=>getComputedStyle(document.documentElement).getPropertyValue('--'+name).trim()||fallback;
const PALET={dot:token('dot','#1e1e1e'),bg:token('canvas','#080808'),line:'#686868',bus:'#3c3c3c',fine:'#292929',text:token('light','#efefef'),sub:token('sub','#aaaaaa'),dim:'#858585',live:'#f4f4f4',bad:token('bad','#eb887c'),warn:token('amber','#e3bb76'),ok:token('ok','#8bc49b')};
const themeHues=()=>({mic:token('audio','#88c9ac'),capture:token('audio','#88c9ac'),aec:token('audio','#88c9ac'),vad:token('vad','#d9c680'),asr:token('asr','#76c8c0'),llm:token('llm','#b9a2e3'),validate:token('validation','#dfb578'),tts:token('tts','#dc9bb8'),pcm:token('pcm','#85b5e3'),playback:token('pcm','#85b5e3'),speaker:token('audio','#88c9ac'),hid:token('hid','#d8b688'),input:token('hid','#d8b688'),fsm:token('session','#bac6d0'),writer:token('led','#a3c78c'),led:token('led','#a3c78c'),rfid:token('hid','#d8b688'),brain:token('llm','#b9a2e3'),echo:token('ref','#afbac7')});
const HUE=themeHues();
const laneHues=()=>({asr:HUE.asr,llm:HUE.llm,tts:HUE.tts,pcm:HUE.pcm,play:HUE.playback});
const LANE_HUE=laneHues();
const mix=(c,a)=>{const m=/^#([0-9a-f]{6})$/i.exec(c),bg=/^#([0-9a-f]{6})$/i.exec(PALET.bg);if(!m||!bg)return c;return '#'+[0,2,4].map(i=>Math.round(parseInt(m[1].slice(i,i+2),16)*a+parseInt(bg[1].slice(i,i+2),16)*(1-a)).toString(16).padStart(2,'0')).join('')};
const MBOX=[1080,575];let fontStretch=1;
const positions={
 mic:[128,232], capture:[220,104], aec:[405,67], vad:[603,67], asr:[809,114],
 llm:[932,226], validate:[923,352], tts:[784,452], pcm:[583,488], playback:[374,463], speaker:[168,432],
 hid:[67,360], input:[326,252], fsm:[525,271], writer:[728,283], led:[849,328], rfid:[320,365],
 brain:[697,206], echo:[340,392]
};
const def={
 mic:['Microphone','USB audio input'],capture:['Audio ingress','PCM frames'],aec:['AEC','Input → clean RMS'],vad:['VAD','Speech endpoint'],asr:['ASR','Transcription'],
 llm:['LLM','Stream generation'],validate:['Validator','Spoken text'],tts:['TTS','Voice synthesis'],pcm:['PCM','Generated buffer'],playback:['Playback','Host playback start'],speaker:['Receiver','Physical output'],
 hid:['Keys + hook','USB HID'],input:['Input router','Button / hook events'],fsm:['Session','Canonical state'],writer:['LED writer','Serial output'],led:['7 keys / 18 LEDs','Command state'],rfid:['RFID','USB reader'],brain:['Dialogue','Request owner'],
 echo:['AEC reference','Playback reference']
};
let observed={},previousCounters=null,previousSequence=null;let labelBoxes=[];let items=[],hovered=null,pinned=null,raf=0,painted=0;

const coord=name=>positions[name];
const spine=[['mic','capture','audio'],['capture','aec','audio'],['aec','vad','audio'],['vad','asr',null,'stt_result'],['asr','llm',null,'llm_request'],['llm','validate',null,'spoken_validation_end'],['validate','tts',null,'tts_request'],['tts','pcm',null,'first_audio_chunk'],['pcm','playback',null,'playback_start'],['playback','speaker','audio']];
const branches=[['hid','input','hid'],['input','fsm','hid'],['fsm','writer',null],['writer','led','lighting'],['rfid','fsm','rfid'],['fsm','brain',null],['brain','llm',null],['playback','echo','audio'],['echo','aec','audio']];
const stageNode={vad:0,asr:1,llm:3,validate:4,tts:5,pcm:6,playback:7};
const nodeLane={asr:'asr',llm:'llm',tts:'tts',pcm:'pcm',playback:'play'};
const yn=x=>typeof x==='number'&&Number.isFinite(x);
const fmt=(x,u='',p=0)=>yn(x)?x.toFixed(p)+u:'—';
const short=s=>typeof s==='string'?s.replaceAll('_',' ').slice(0,39):'—';
function line(a,b,col,w=1,dash=[]){g.strokeStyle=col;g.lineWidth=w;g.setLineDash(dash);g.beginPath();g.moveTo(a[0],a[1]);g.lineTo(b[0],b[1]);g.stroke();g.setLineDash([])}
function box(x,y,w,h,col,fill=false){if(fill){g.fillStyle=col;g.fillRect(x,y,w,h)}else{g.strokeStyle=col;g.lineWidth=1;g.strokeRect(x,y,w,h)}}
function txt(x,y,s,color=PALET.sub,size=11,align='left',bold=false){g.save();g.translate(x,y);g.scale(1,fontStretch);g.font=(bold?'600 ':'')+size+'px '+F;g.fillStyle=color;g.textAlign=align;g.fillText(s,0,0);g.restore();g.textAlign='left'}
function nodeText(x,y,title,detail,align,color,metric){
 g.save();g.translate(x,y);g.scale(1,fontStretch);g.textAlign=align;
 g.font='600 13px '+F;const a=g.measureText(title).width;g.font='11px '+F;const b=g.measureText(detail).width;
 const width=Math.max(a,b),left=align==='right'?-width-2:align==='center'?-width/2-2:-2;
 labelBoxes.push([x+left,y-11*fontStretch,width+4,27*fontStretch,title]);g.fillStyle=PALET.bg;g.fillRect(left,-11,width+4,27);
 g.font='600 13px '+F;g.fillStyle=color;g.fillText(title,0,0);
 g.font='11px '+F;g.fillStyle=metric;g.fillText(detail,0,13);g.restore();g.textAlign='left';
}
function circ(x,y,r,col,filled=false){g.beginPath();g.arc(x,y,r,0,Math.PI*2);if(filled){g.fillStyle=col;g.fill()}else{g.strokeStyle=col;g.lineWidth=1;g.stroke()}}
function colorrole(d,r){if(!isDataLive())return 'unknown';let t=d.usb?.[r];if(t?.fresh===false)return 'unknown';return t?.bound===true&&t?.observed==='present'?'bound':t?.observed==='present'?'unbound':t?.observed?'down':'unknown'}
function point(a,b,u){return [a[0]+(b[0]-a[0])*u,a[1]+(b[1]-a[1])*u]}
function signode(d,p,name){
 let c=d.capture||{},t=p.times_ms||{},o=p.optional_ms||{},z=d.writer||{},latest=(p.routes||[]).at(-1)?.points||[],present=isDataLive();
 const vadAge=Object.hasOwn(p.boundary_ages_s||{},'vad_decision')?p.boundary_ages_s.vad_decision:(p.trace!=='active'?latest[0]:null);
 let source={mic:c.source?fmt(db(c.rms),' dB',1):'RMS —',capture:yn(c.frames)?fmt(c.frames)+' fr':'— fr',aec:fmt(db(c.clean_rms),' dB',1),vad:yn(vadAge)&&vadAge>=0?fmt(vadAge,'s',1)+' ago':'—',
 asr:fmt(t.asr,' ms'),llm:'last '+fmt(p.gen_tok_s,' t/s',1)+' · '+fmt(t.ttft,' ms'),validate:fmt(o.validation,' ms'),tts:fmt(t.ttfa,' ms'),pcm:fmt(p.tasks?.queued_chunks)+' chunks',playback:fmt(t.host_play,' ms'),speaker:colorrole(d,'audio')==='bound'?'acoustics unmeasured':colorrole(d,'audio'),
 hid:!present?'—':Array.isArray(d.hid?.pressed)?(d.hid.pressed.length?'pressed '+d.hid.pressed.join(','):'keys released'):'unknown',input:fmt(d.hid?.events)+' events',
 fsm:short(d.mode),writer:fmt(z.pending_batches)+' queued',led:lightCommandCount(d.led),
 rfid:colorrole(d,'rfid'),brain:fmt(p.tasks?.active_tasks)+' tasks',echo:fmt(db(c.ref_rms),' dB',1)};
 return source[name]||'—'
}
function pathPoints(a,b,main){
 const A=coord(a),B=coord(b);
 if(main){
   // Move between the actual stage coordinates along the perimeter, around the control plane.
   const c=[527,275],v=[(A[0]+B[0])/2-c[0],(A[1]+B[1])/2-c[1]];
   const m=[(A[0]+B[0])/2+v[0]*.15,(A[1]+B[1])/2+v[1]*.19],pts=[];
   for(let i=0;i<=36;i++){let t=i/36,u=1-t;pts.push([u*u*A[0]+2*u*t*m[0]+t*t*B[0],u*u*A[1]+2*u*t*m[1]+t*t*B[1]])}return pts;
 }
 return [A,B]
}
function pathStroke(pts,col,width,dash=[]){g.strokeStyle=col;g.lineWidth=width;g.setLineDash(dash);g.beginPath();g.moveTo(...pts[0]);pts.slice(1).forEach(p=>g.lineTo(...p));g.stroke();g.setLineDash([])}
function sampleAlong(pts,k){const j=Math.min(pts.length-2,Math.max(0,Math.floor(k*(pts.length-1))));return point(pts[j],pts[j+1],k*(pts.length-1)-j)}
function dataClock(){return now+(held?0:Math.min(3,Math.max(0,performance.now()-received)/1000))}
const reducedMotion=window.matchMedia('(prefers-reduced-motion: reduce)');
function animate(stamp){
 if(stamp-painted>125){draw();painted=stamp}
 if(!held&&!document.hidden&&!reducedMotion.matches&&lastPulse())raf=requestAnimationFrame(animate);else raf=0
}
function lastPulse(){const a=(ph().routes||[]).at(-1)?.points||[],shift=Math.max(0,performance.now()-received)/1000;return (src?.data&&a.some(v=>yn(v)&&v>=0&&v+shift<1.6))||(isFastLive()&&Object.keys(fastDisplay?.pipeline?.boundary_ages_s||{}).some(k=>{const v=fastEdgeAge(k);return yn(v)&&v>=0&&v<1.6}))||Object.values(observed).some(t=>performance.now()-t<650)}
function kick(){if(!raf&&!held&&!document.hidden&&!reducedMotion.matches&&lastPulse())raf=requestAnimationFrame(animate)}
function observedCounters(){
 if(!isDataLive()){previousCounters=null;observed={};return}
 const seq=[src?.seq,fastDisplay?.live_seq,fastDisplay?.sampled_unix].join(':');if(seq===previousSequence)return;previousSequence=seq;
 const d=data();if(d.hardwareAwaiting===true){previousCounters=null;observed={};return}const capture=d.capture||{},writer=d.writer||{},values={capture:capture.frames,hid:d.hid?.events,writer:writer.written_batches};
 if(previousCounters){
  for(const key of Object.keys(values)){
   if(yn(values[key])&&yn(previousCounters[key])&&values[key]>previousCounters[key])observed[key]=performance.now();
  }
 }
 previousCounters=values;
}
function edgePulse(a,b){const key=a==='mic'&&b==='capture'?'capture':a==='hid'&&b==='input'?'hid':a==='writer'&&b==='led'?'writer':null,stamp=key?observed[key]:null;
 if(!held&&yn(stamp)&&performance.now()-stamp<650)return (performance.now()-stamp)/650;return null}
function recentAge(p,edge,from,to,clockShift){
 const liveAge=edge?fastEdgeAge(edge):null;if(yn(liveAge)&&liveAge>=0&&liveAge<1.6)return liveAge;
 let st=stageNode[to],t=(p.routes||[]).at(-1),v=st===undefined?null:t?.points?.[st];
 // A real boundary is stored in the trace and belongs to that route; event arrival can be delayed.
 if(edge==='llm_request')v=t?.points?.[2];
 if(edge==='spoken_validation_end')v=t?.points?.[4];
 if(edge&&yn(v)&&v>=0&&v+clockShift<1.6)return v+clockShift;
 return null;
}
function draw(){
 const b=c.getBoundingClientRect(),width=Math.round(b.width),height=Math.round(b.height),ratio=Math.min(2,window.devicePixelRatio||1);
 if(width<12||height<12)return;
 if(c.width!==width*ratio||c.height!==height*ratio){c.width=Math.round(width*ratio);c.height=Math.round(height*ratio)}
 g.setTransform(ratio,0,0,ratio,0,0);box(0,0,width,height,PALET.bg,true);
 const sy=Math.min(width/MBOX[0],height/MBOX[1]),sx=Math.min(width/MBOX[0],sy*1.57),off=[(width-MBOX[0]*sx)/2,(height-MBOX[1]*sy)/2];fontStretch=Math.min(1.43,sx/sy);
 g.translate(...off);g.scale(sx,sy);items=[];labelBoxes=[];
 const d=data(),p=ph(),nowShift=held?0:Math.min(5,Math.max(0,performance.now()-received)/1000),live=isDataLive();
 const q=p.tasks||{},t=p.routes||[],last=t.at(-1),lastState=last?.active?'active':last?.outcome||'no trace';
 let latest=last?.points?.filter(v=>yn(v)&&v>=0).reduce((a,v)=>Math.min(a,v),Infinity);let current=yn(latest)&&latest<3;
 // Dotted measurement grid and actual stage bins around the routing arc, independent of flow lines.
 const bw=MBOX[0],bh=MBOX[1];for(let x=14;x<bw-8;x+=13)for(let y=14;y<bh-8;y+=13)box(x,y,1,1,PALET.dot,true);
 for(let i=0;i<=2;i++){let y=551+i*5;line([28,y],[45,y],PALET.fine)}
 txt(25,27,'USB   '+(live?['audio','hid','lighting'].filter(r=>colorrole(d,r)==='bound').length+'/3 core links':'unavailable'),PALET.sub,10);
 txt(bw-26,27,live?'Measured stage boundaries':'No current source',live?PALET.sub:PALET.warn,10,'right');
 // The main perimeter is the speech route. Thin individual rails stay visible in idle.
 for(const [a,b,role,event] of spine.concat(branches)){
   const main=spine.some(e=>e[0]===a&&e[1]===b),pts=pathPoints(a,b,main),roleState=role?colorrole(d,role):'logical',down=roleState==='down',unbound=roleState==='unbound',unknown=roleState==='unknown'||!live,available=!down&&!unknown&&!unbound,hue=HUE[b]||HUE[a]||PALET.sub;
   const moving=available&&!d.hardwareAwaiting&&!reducedMotion.matches;const motion=moving?edgePulse(a,b):null,pulse=moving?recentAge(p,event,a,b,nowShift):null;
   const col=down?(role==='rfid'&&rfidPolicy(d)!=='required'?PALET.warn:PALET.bad):unbound?PALET.warn:unknown?'#505050':mix(hue,main?.63:roleState==='bound'?.60:.40);
   if(main&&available){
     // Trace bundles encode multiplicity per adjacent measured pair. No knots for unmeasured stages.
     const i=stageNode[a],j=stageNode[b],actual=t.map(r=>({v0:r.points?.[i],v1:r.points?.[j],outcome:r.outcome})).filter(r=>i!==undefined&&j!==undefined&&yn(r.v0)&&yn(r.v1)&&r.v0>=r.v1);
     if(actual.length>1){
      let dx=pts.at(-1)[0]-pts[0][0],dy=pts.at(-1)[1]-pts[0][1],len=Math.hypot(dx,dy)||1;
      actual.forEach((v,k)=>{
       const delta=(k-(actual.length-1)/2)*1.6,lat=Math.min(8,Math.log1p((v.v0-v.v1)*1000)*1.1),a0=delta+lat;
       pathStroke(pts.map(([x,y],j)=>{let envelope=Math.sin(Math.PI*j/(pts.length-1));return[x+a0*envelope*dy/len,y-a0*envelope*dx/len]}),
        v.outcome==='completed'?mix(hue,.56):mix(hue,.27),.65,v.outcome==='superseded'?[1.25,2]:[]);
      })
     }
   }
   if(main&&available){
     const u=stageNode[a],v=stageNode[b],raw=t.map(row=>({ms:yn(row.points?.[u])&&yn(row.points?.[v])?(row.points[u]-row.points[v])*1000:null,active:row.active,outcome:row.outcome})).filter(row=>yn(row.ms)&&row.ms>=0&&row.ms<=60000);
     // A duration histogram along the edge itself: oldest retained trace nearest source. Each
     // stroke extends outwards by log duration (cap 5 seconds). Dashed failures remain dim.
     if(raw.length){let mid=sampleAlong(pts,.5),orient=[mid[0]-527,mid[1]-275],norm=Math.hypot(...orient)||1;
       let normal=orient.map(x=>x/norm),frac=.76/(raw.length+1),peak=raw.at(-1),glyphs=[];
       raw.forEach((v,i)=>{let pt=sampleAlong(pts,.12+(i+1)*frac),length=3+Math.log1p(Math.min(5000,v.ms))/Math.log1p(5000)*31,
         end=[pt[0]+normal[0]*length,pt[1]+normal[1]*length],green=i===raw.length-1,stroke=green?hue:v.outcome==='completed'?mix(hue,.57):mix(hue,.34);
         line(pt,end,stroke,green?1.3:.85,v.outcome==='superseded'?[1.5,2]:[]);if(green)box(end[0]-1.6,end[1]-1.6,3.2,3.2,stroke,true);
       });
     }
   }
   pathStroke(pts,col,main?1.55:.95,down||unknown||unbound?[3,5]:main?[]:[4,3]);
   if(pts.length>1){
     let tip=sampleAlong(pts,.74),ahead=sampleAlong(pts,.76),ang=Math.atan2(ahead[1]-tip[1],ahead[0]-tip[0]);
     line([tip[0]-5*Math.cos(ang-.5),tip[1]-5*Math.sin(ang-.5)],tip,col,1);line([tip[0]-5*Math.cos(ang+.5),tip[1]-5*Math.sin(ang+.5)],tip,col,1);
   }
   if(pulse!==null||motion!==null){
     // Show a short afterglow for a measured arrival; the sweep is visual emphasis, not claimed packet transit.
     const u=motion!==null?.1+.8*motion:Math.min(.91,.42+pulse*.33),at=sampleAlong(pts,u);
     for(let j=0;j<7;j++){const pos=sampleAlong(pts,Math.max(.09,u-j*.028));g.globalAlpha=(7-j)/8;box(pos[0]-1.5,pos[1]-1.5,3,3,hue,true)}g.globalAlpha=1;
     circ(at[0],at[1],4,hue,true)
   }
 }
 // Control plane enclosure is a measured owner mode and its connections, not an arbitrary "brain."
 {
 const fx=305,fy=128;
 txt(fx,fy,'Capture',HUE.capture,10);txt(fx,fy+17,fmt(d.capture?.frames)+' frames',PALET.text,13);
 txt(fx,fy+30,'drops '+fmt(d.capture?.drops),PALET.sub,10);
 txt(fx+167,fy,'PCM queue',HUE.pcm,10);txt(fx+167,fy+17,fmt(q.queued_chunks)+' chunks',PALET.text,13);
 txt(fx+167,fy+30,fmt(q.queued_bytes)+' bytes',PALET.sub,10);
 txt(fx+333,fy,'LED transport',HUE.writer,10);txt(fx+333,fy+17,fmt(d.writer?.written_batches)+' batches',PALET.text,13);
 txt(fx+333,fy+30,'dropped '+fmt(d.writer?.dropped_batches)+'  failed '+fmt(d.writer?.failed_batches),PALET.sub,10);
 // A horizontal hardware-counter strip, not decorative telemetry.
 line([fx-7,fy+39],[fx+461,fy+39],'#333333',1);
 g.strokeStyle='#434343';g.setLineDash([2,4]);g.strokeRect(284,197,458,198);g.setLineDash([]);box(297,191,116,14,PALET.bg,true);txt(301,202,'Control plane',PALET.sub,10);
 // A pinned technical raster provides actual evidence even when no new turn is active.
 // Bins from 20 s rolling event counters, not a waveform or invented tensor.
 const lanes=['asr','llm','tts','pcm','play'],binx=360,biny=322,step=7.15;
 lanes.forEach((name,j)=>{
  txt(binx-8,biny+j*10+5,name.toUpperCase(),LANE_HUE[name],9,'right');let row=p.activity?.[name];
  for(let k=0;k<40;k++){let n=row?.[k],v=yn(n)&&n>0,opacity=v?Math.min(.95,.29+Math.log1p(n)*.21):1;g.globalAlpha=opacity;box(binx+k*step,biny+j*10,5.1,6.6,v?LANE_HUE[name]:yn(n)?'#262626':'#191919',true)}
  g.globalAlpha=1;
 });
 txt(binx,biny+56,'−20s',PALET.dim,8);txt(binx+40*step,biny+56,'now',PALET.dim,8,'right');
}
 const anchors={
  mic:[-18,-18,'right'],capture:[0,31,'center'],aec:[0,32,'center'],vad:[0,32,'center'],asr:[0,31,'center'],
  llm:[-23,-16,'right'],validate:[23,16,'left'],tts:[0,31,'center'],pcm:[0,-22,'center'],playback:[0,29,'center'],speaker:[-20,13,'right'],
  hid:[16,19,'left'],input:[0,-22,'center'],fsm:[-17,-14,'right'],writer:[0,-21,'center'],led:[16,-16,'left'],rfid:[-18,-20,'right'],brain:[0,-23,'center'],echo:[18,10,'left']
 };
 const physical={mic:'audio',capture:'audio',speaker:'audio',hid:'hid',writer:'lighting',led:'lighting',rfid:'rfid'};
 for(const name of Object.keys(def)){
   let [x,y]=coord(name),a=anchors[name],st=stageNode[name],v=st===undefined?null:last?.points?.[st],age=yn(v)&&v>=0?v+nowShift:null,
   recent=live&&age!=null&&age<1.55,role=physical[name],r=role?colorrole(d,role):'logical',lost=r==='down',unbound=r==='unbound',unsure=r==='unknown'||!live,hue=HUE[name];
   // Actual 20-second per-stage bin stacks, displayed as rings of pixels around node;
   // a zero bin is absent, occupied bins brighten proportional to count.
   const lane=nodeLane[name],bins=p.activity?.[lane];
   if(live&&Array.isArray(bins)&&bins.length===40){for(let b=0;b<40;b++){let val=bins[b],phi=-Math.PI*.78+2*Math.PI*b/40,rad=17;
     if(!yn(val)||val===0)continue;let count=Math.min(6,Math.ceil(Math.log2(val+1)));
     for(let k=0;k<count;k++){let rr=rad+k*3,alpha=.27+(k===0?.34:.17);g.globalAlpha=alpha;box(x+rr*Math.cos(phi)-1.2,y+rr*Math.sin(phi)-1.2,2.4,2.4,hue,true)}
   }g.globalAlpha=1}
   const nodeColor=lost?(role==='rfid'&&rfidPolicy(d)!=='required'?PALET.warn:PALET.bad):unbound?PALET.warn:unsure?'#777777':recent?hue:mix(hue,.78),radius=name==='fsm'?10:7;
   circ(x,y,radius+4,unsure?'#343434':mix(hue,.33));circ(x,y,radius,PALET.bg,true);circ(x,y,radius,nodeColor);
   if(recent||r==='bound'){box(x-2.3,y-2.3,4.6,4.6,nodeColor,true)}else if(lost){line([x-3,y-3],[x+3,y+3],nodeColor,1.3);line([x-3,y+3],[x+3,y-3],nodeColor,1.3)}else circ(x,y,2.2,nodeColor);
   const detail=signode(d,p,name),[dx,dy,align]=a,nx=x+dx,ny=y+dy;
   nodeText(nx,ny,def[name][0],detail,align,lost?(role==='rfid'&&rfidPolicy(d)!=='required'?PALET.warn:PALET.bad):unbound?PALET.warn:unsure?PALET.dim:hue,lost?(role==='rfid'&&rfidPolicy(d)!=='required'?PALET.warn:PALET.bad):unbound?PALET.warn:recent?PALET.text:PALET.sub);
   items.push({name,x,y,note:def[name][1]+' · '+detail+(r==='unbound'?' · present, not bound':'')+(yn(age)?' · last observed '+fmt(age,'s',1)+' ago':'')})
 }
 // Last trace markers are not a current activity signal.
 const traceTail=(last?.points||[]).filter(v=>yn(v)&&v>=0);const intervals=p.times_ms||{},cap=d.capture||{};
 const ageText=traceTail.length?fmt(Math.min(...traceTail),'s ago',1):'—';
 const xx=21,yy=bh-33;
 txt(xx,yy,'Last turn',PALET.sub,10);txt(xx+87,yy,live?short(lastState):'unavailable',live?PALET.text:PALET.bad,11);
 txt(355,yy,'Voice trace',PALET.sub,10);txt(445,yy,traceTail.length?traceTail.length+'/8 marks · '+ageText:'—',PALET.text,11);
 txt(bw-18,yy,live?'Capture '+(cap.heartbeat_s!=null?fmt(cap.heartbeat_s*1000,' ms',0)+' HB':'—'):'No local sample',live?PALET.sub:PALET.bad,10,'right');
 // The browser test checks actual font-measured label boxes at each responsive size.
 let collisions=0,pairs=[];for(let i=0;i<labelBoxes.length;i++)for(let j=i+1;j<labelBoxes.length;j++){let [x,y,w,h]=labelBoxes[i],[a,b,c0,d0]=labelBoxes[j];if(Math.min(x+w,a+c0)-Math.max(x,a)>1&&Math.min(y+h,b+d0)-Math.max(y,b)>1){collisions++;pairs.push(labelBoxes[i][4]+' / '+labelBoxes[j][4])}}
 c.dataset.labelOverlaps=String(collisions);c.dataset.labelPairs=pairs.join('; ');
 const focus=hovered||pinned,node=items.find(a=>a.name===focus);
 if(node){circ(node.x,node.y,14,PALET.live);label.textContent=node.note;label.hidden=false}else label.hidden=true;
 $('#routeStatus').textContent=src?.data?t.length+' measured turns retained':live?'Archive unavailable · live state':'no current data';$('#topoSummary').textContent=live?(typeof p.edge==='string'&&yn(p.edge_age_s)&&p.edge_age_s>=0?'Last '+short(p.edge)+' '+fmt(p.edge_age_s,'s',1)+' ago':d.handset==='up'?'Handset up':d.handset==='down'?'Handset down':'Handset unknown'):'No current sample';
}
c.addEventListener('pointermove',ev=>{let b=c.getBoundingClientRect(),scale=Math.min(b.width/MBOX[0],b.height/MBOX[1]),sx=Math.min(b.width/MBOX[0],scale*1.57),x=(ev.clientX-b.left-(b.width-MBOX[0]*sx)/2)/sx,y=(ev.clientY-b.top-(b.height-MBOX[1]*scale)/2)/scale;
 let best=items.reduce((a,v)=>Math.hypot(v.x-x,v.y-y)<Math.hypot((a?.x??-1e4)-x,(a?.y??-1e4)-y)?v:a,null);hovered=best&&Math.hypot(best.x-x,best.y-y)<42?best.name:null;draw()});
c.addEventListener('pointerleave',()=>{hovered=null;draw()});c.onclick=()=>{pinned=pinned===hovered?null:hovered;draw()};
c.onkeydown=e=>{if(e.key==='Escape'){pinned=null;hovered=null;draw();return}if(e.key==='ArrowRight'||e.key==='ArrowLeft'){let i=items.findIndex(v=>v.name===pinned);pinned=items[(i+(e.key==='ArrowRight'?1:-1)+items.length)%items.length]?.name;draw();e.preventDefault()}};
new ResizeObserver(draw).observe(c);document.addEventListener('visibilitychange',()=>{if(!document.hidden){draw();kick()}});
window.refreshTopology=()=>{observedCounters();draw();kick()};
// A theme change cannot synthesize a hardware pulse or rebaseline counters.
window.refreshTopologyTheme=()=>{Object.assign(HUE,themeHues());Object.assign(LANE_HUE,laneHues());PALET.ok=token('ok','#8bc49b');if(!document.hidden)draw()};draw();kick();
})();
