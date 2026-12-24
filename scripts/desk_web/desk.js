'use strict';
const $=s=>document.querySelector(s), $$=s=>Array.from(document.querySelectorAll(s));
const C={base:'#0b0d0e',grid:'#252b2a',sub:'#959f9a',soft:'#59645e',paper:'#edf1eb',green:'#b9f386',cold:'#95a9ab',warn:'#f0b765',red:'#f58676'};
const ST=[['vad_decision','VAD','Speech end'],['stt_result','ASR','ASR result'],['llm_request','LLM','LLM request'],['llm_first_token','LLM','First token'],['spoken_validation_end','CHECK','Validation'],['tts_request','TTS','TTS request'],['first_audio_chunk','PCM','First buffer'],['playback_start','OUT','Host playback']];
const ROLES=['audio','hid','lighting','rfid'], LANE=['asr','llm','tts','pcm','play'], COLORS=['#889a9d','#b9f386','#9bab9f','#cad0bf','#e3e8dc'];
const DOC=['Digit 7','Fill 7','Digit 6','Fill 6','Bear','Comp. 6','Fill 5','Digit 5','Digit 4','Fill 4','Fill 3','Digit 3','Digit 2','Fill 2','Fill 1','Digit 1','Comp. 7','Weather'];
const F='"Iosevka Term","Cascadia Mono",Consolas,"Liberation Mono",monospace';
let now=Date.now()/1000,view='map',win=0,held=false,src=null,received=0,lastSeq=null,hover=null,selection=null,front=[],timeline=[],edgeLog=[],prior={},hf=null,hprev=null,deskStatus='Connecting',frame=0,lastRefresh=0;
const history={mic:[],clean:[],ref:[],cpu:[],ram:[],gpu:[],vram:[],rx:[],tx:[],compute:[],busy:[]};let hfStamp=-1,netId=null,netSample=null;
const n=x=>typeof x==='number'&&Number.isFinite(x), num=(x,u='',p=0)=>n(x)?x.toFixed(p)+u:'—',pretty=s=>typeof s==='string'?s.replaceAll('_',' '):'—', db=v=>n(v)?Math.max(-72,20*Math.log10(Math.max(1e-8,v))):null;
const esc=s=>String(s??'—').replace(/[<>&"']/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;',"'":'&#39;'}[c]));
function note(k){edgeLog.unshift([now,k]);edgeLog=edgeLog.slice(0,40)}
function push(k,v){const a=history[k];a.push(n(v)?v:null);if(a.length>160)a.shift()}
function data(){return src?.data||{}}
function ph(){return data().pipeline||{}}
$('#tohost').onclick=()=>{let e=$('#hostDetail');e.hidden=!e.hidden;$('#tohost').textContent=e.hidden?'＋':'−'};
function toggleHold(){held=!held;$('#pause').textContent=held?'▶':'Ⅱ';$('#pause').setAttribute('aria-pressed',String(held));if(!held){lastSeq=null;poll()}stat()}
$('#pause').onclick=toggleHold;$('#full').onclick=()=>document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen().catch(()=>{});
$$('[data-sec]').forEach(b=>b.onclick=()=>{win=+b.dataset.sec;$$('[data-sec]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));selection=null;redraw(true)});
document.addEventListener('keydown',e=>{if(/INPUT|TEXTAREA/.test(e.target.tagName)||e.ctrlKey||e.altKey||e.metaKey)return;
if(e.key===' '&&e.target.tagName!=='BUTTON'){toggleHold();e.preventDefault()}if(e.key.toLowerCase()==='f')$('#full').click();if(e.key==='Escape'){selection=null;hover=null;redraw(true)}})
const cv=$('#scene'),cx=cv.getContext('2d',{alpha:false});
function mouse(e){let r=cv.getBoundingClientRect();return [e.clientX-r.left,e.clientY-r.top]}
cv.onpointermove=e=>{let [x,y]=mouse(e),best=null,limit=260;for(const p of front){let d=(p.x-x)**2+(p.y-y)**2;if(d<limit){best=p;limit=d}}hover=best;redraw()};cv.onpointerleave=()=>{hover=null;redraw()};cv.onclick=()=>{selection=selection===hover?.id?null:hover?.id;redraw()};cv.onkeydown=e=>{if(e.key==='ArrowRight'||e.key==='ArrowLeft'){if(!front.length)return;let i=front.findIndex(p=>p.id===selection);selection=front[(i+(e.key==='ArrowLeft'?-1:1)+front.length)%front.length].id;redraw();e.preventDefault()}}
const PAW='<path d="M37 99Q42 91 56 94C69 98 72 92 70 82L60 42Q57 22 71 18Q82 16 88 30Q95 9 109 11Q125 11 128 29Q144 15 153 29Q162 39 155 52Q169 52 172 64Q175 75 165 82Q160 86 158 101Q149 153 113 158Q81 163 53 141Q26 120 30 110Q30 104 37 99Z"/>';
const PADS=[[53,113,12],[75,39,11],[109,32,11],[143,43,11],[157,69,11],[91,113,17],[127,113,17]],kfill=[14,13,10,9,6,3,1],kdigit=[15,12,11,8,7,2,0];
function paw(d){let led=d.led||[],pressed=d.hid?.pressed,down=d.usb?.lighting?.bound!==true,art='<svg viewBox="0 0 280 169" role="img" aria-label="Handset, seven keys and desired LED state"><g stroke="#6b756d" fill="none" stroke-width="1.25">'+PAW+'</g>';PADS.forEach(([x,y,r],i)=>{let on=!down&&led[kfill[i]]===1,seen=Array.isArray(pressed)&&pressed.includes(i+1),f=on?'#b9f386':'#151a17';art+='<g><'+(i<5?'circle cx="'+x+'" cy="'+y+'" r="'+r+'"':'rect x="'+(x-12)+'" y="'+(y-20)+'" width="24" height="44" rx="8"')+' fill="'+f+'" stroke="'+(seen?'#fff':down?'#575e58':'#7a857c')+'" '+(down?'stroke-dasharray="3 3"':'')+' stroke-width="'+(seen?2:1)+'"/><text x="'+x+'" y="'+(i<5?y+4:y+12)+'" font-size="12" font-family="monospace" text-anchor="middle" fill="'+(on?'#17220c':!down&&led[kdigit[i]]===1?'#e1ffc6':'#b4bdb6')+'">'+(i+1)+'</text></g>'});
art+='<g fill="none" stroke="'+(!down&&led[4]===1?'#e1ffc6':'#9da89f')+'" stroke-width="1.25"><circle cx="87.5" cy="99.5" r="2"/><circle cx="95.5" cy="99.5" r="2"/><ellipse cx="91.5" cy="104" rx="5.6" ry="5"/><path d="M89 104h1m3 0h1m-4 2h3"/></g><g stroke="'+(!down&&led[17]===1?'#e1ffc6':'#9da89f')+'" stroke-width="1.25" fill="none"><path d="M121 105Q119 102 122 101Q123 97 126 100Q131 98 131 103Q135 104 131 106h-10"/><path d="M123 111h8m-8 0 2-1.6m-2 1.6 2 1.6"/></g>';let up=d.handset==='up',has=typeof d.handset==='string';art+='<g transform="translate(183 '+(up?31:65)+')" fill="none" stroke="'+(has?'#aab3ab':'#58625c')+'"><path d="M1 22Q27 -3 65 4Q76 5 77 9L75 18Q73 22 68 20Q38 12 9 32Q5 34 3 30Z"/></g><text x="193" y="130" font-family="monospace" font-size="10" fill="#9da89f">'+(up?'off hook':has?'on hook':'unknown')+'</text></svg>';return art}
function spark(arr,ceil,color){let pts=[],seg=[],lo=0;arr=arr.slice(-80);let w=130,h=18;const flush=()=>{if(seg.length)pts.push('<polyline fill="none" stroke="'+color+'" stroke-width="1.5" points="'+seg.join(' ')+'"/>');seg=[]};arr.forEach((v,i)=>{if(!n(v)){flush();return}let x=w*(80-arr.length+i)/79,y=16-14*Math.min(1,Math.max(0,(v-lo)/(ceil-lo||1)));seg.push(x.toFixed(1)+','+y.toFixed(1));if(i===arr.length-1)pts.push('<circle cx="'+x+'" cy="'+y+'" r="1.6" fill="'+color+'"/>')});flush();return '<svg viewBox="0 0 132 18" preserveAspectRatio="none" aria-hidden="true"><path d="M0 16h130" stroke="#313633"/>'+pts.join('')+'</svg>'}
function line(lbl,c,val){return '<div class="measure"><span>'+esc(lbl)+'</span>'+c+'<strong>'+esc(val)+'</strong></div>'}
function ss(a){return typeof a==='string'?a.slice(0,55):'—'}
function updatePanels(){const d=data(),p=ph(),c=d.capture||{},usb=d.usb||{},t=p.times_ms||{},w=hf||{},g=(w.adapters||[]).find(a=>a.vendor===0x10de)||(w.adapters||[])[0]||{},valid=src?.data!=null;
$('#runtime').textContent=pretty(d.runtime);$('#deviceArt').innerHTML=paw(d);$('#devstate').innerHTML=['Hook',pretty(d.handset),'Mode',pretty(d.mode),'Light command',Array.isArray(d.led)?d.led.filter(x=>x===1).length+' / 18':'—'].map((s,i)=>i%2?'<dd>'+esc(s)+'</dd>':'<dt>'+esc(s)+'</dt>').join('');
const recovery=d.usb_host_recovery||{};$('#usb').innerHTML=ROLES.map(r=>{const x=usb[r]||{},u=x.observed==='present'&&x.bound===true,b=x.observed!=null&&!u;return '<div class="row"><i class="'+(u?'up':b?'down':'')+'"></i><b>'+r.toUpperCase()+'</b><span>'+esc(u?'bound':recovery.state==='retry'&&recovery.roles?.[r]?pretty(recovery.roles[r])+' · '+num(recovery.retry_in_s,'s'):pretty(x.observed))+'</span></div>'}).join('');
let pe=(Array.isArray(p.tail)?p.tail:[]).filter(e=>Array.isArray(e)&&n(e[1])&&e[1]<120).map(e=>[now-e[1],pretty(e[0])]);let recent=[...edgeLog,...pe].sort((a,b)=>b[0]-a[0]).slice(0,7);$('#edges').innerHTML=recent.map(([time,msg])=>'<div class="edge"><time>'+esc(new Date(time*1000).toLocaleTimeString('en-GB',{hour12:false}))+'</time><span>'+esc(msg)+'</span></div>').join('')||'<span class="missing">No changes observed.</span>';
$('#nEdges').textContent=p.events_window!=null?num(p.events_window)+' retained':edgeLog.length+' local';$('#levels').innerHTML=[['IN','mic',c.rms],['AEC out','clean',c.clean_rms],['Reference','ref',c.ref_rms]].map(([l,k,v],i)=>line(l,spark(history[k].map(a=>n(a)?a+72:null),72,i?'#9daa9b':C.green),num(db(v),'',1))).join('');
$('#traceFlag').textContent=p.trace?pretty(p.outcome||p.trace):'No trace';$('#spans').innerHTML=[['ASR','asr'],['First token','ttft'],['TTS → PCM','ttfa'],['Host write','host_play']].map(([l,k])=>line(l,'<div class="scale"><i style="width:'+(n(t[k])?Math.min(100,Math.log1p(t[k])/Math.log1p(10000)*100):0)+'%"></i></div>',num(t[k],' ms'))).join('');
$('#vitals').innerHTML=[['CPU','cpu',w.cpu,100,'%'],['GPU 3D','gpu',g.g3d,100,'%'],['GPU busy','busy',src?.gpu_busy,100,'%'],['Compute','compute',g.compute,100,'%'],['VRAM','vram',n(g.dedicated_mib)?g.dedicated_mib/1024:null,n(g.capacity_mib)?g.capacity_mib/1024:Math.max(1,...history.vram.filter(n)),' GiB'],['RAM','ram',n(w.used_mib)?w.used_mib/1024:null,n(w.total_mib)?w.total_mib/1024:Math.max(1,...history.ram.filter(n)),' GiB']].map(([l,k,v,max,u])=>line(l,spark(history[k],max,C.cold),num(v,u,1))).join('');
lower(d,w,g);$('#source').textContent=src?.fixture?'Synthetic playback':'Local · read only';$('#healthfoot').textContent=valid?(n(src?.seq)?'Sample '+src.seq:''):'Waiting for local server';stat()}
function stat(){let missing=!src?.data;$('#state').textContent=held?'Display held':missing?(src?.error||deskStatus):src.fixture?'Fixture feed':'Feed live';$('#onlineDot').classList.toggle('on',!held&&!missing&&!src.fixture);$('#onlineDot').style.background=held||src?.fixture?'#dfa960':missing?'#f58676':''}
function ingest(s){received=performance.now();src=s;now=n(s.now)?s.now:Date.now()/1000;let d=s.data||{},u=d.usb||{};if(s.seq!==lastSeq||s.seq==null){const state={feed:!!s.data,hook:d.handset??null,...Object.fromEntries(ROLES.map(r=>[r,u[r]?.observed??null]))};for(const k in state){if(k in prior&&prior[k]!==state[k])note(k==='feed'?(state.feed?'Feed restored':'Feed lost'):k+' → '+pretty(state[k]))}prior=state;lastSeq=s.seq;
for(const [k,v] of [['mic',d.capture?.rms],['clean',d.capture?.clean_rms],['ref',d.capture?.ref_rms]])push(k,db(v))}
hf=s.host||null;if(hf&&(s.host_stamp==null||s.host_stamp!==hfStamp)){hfStamp=s.host_stamp;const g=(hf.adapters||[]).find(a=>a.vendor===0x10de)||(hf.adapters||[])[0]||{};const links=(hf.interfaces||[]).filter(a=>a.up&&n(a.rx_bps)&&n(a.tx_bps)).sort((a,b)=>(b.rx_bps+b.tx_bps)-(a.rx_bps+a.tx_bps)),net=links.find(a=>a.id===netId)||links[0]||{};netSample=net;
if(net.id!==netId){history.rx.length=0;history.tx.length=0;netId=net.id??null}
for(const [k,v] of Object.entries({cpu:hf.cpu,ram:n(hf.used_mib)?hf.used_mib/1024:null,gpu:g.g3d,compute:g.compute,vram:n(g.dedicated_mib)?g.dedicated_mib/1024:null,rx:net.rx_bps,tx:net.tx_bps,busy:s.gpu_busy}))push(k,v)}
else if(!hf&&hprev){for(const k of ['cpu','ram','gpu','compute','vram','rx','tx','busy'])push(k,null)}hprev=hf;
updatePanels();redraw(true)}
let polling=false;async function poll(){if(held||polling||document.hidden)return;polling=true;try{const r=await fetch('/snapshot',{cache:'no-store',signal:AbortSignal.timeout(2400)});if(!r.ok)throw Error(r.status===401?'Sign-in expired':'Feed unavailable');const s=await r.json();if(!held)ingest(s)}catch(e){if(!held)ingest({now:Date.now()/1000,error:e.message==='Sign-in expired'?e.message:'Feed offline',data:null,host:null})}finally{polling=false}}
function text(x,y,s,color=C.sub,size=11,align='left',bold=false){cx.fillStyle=color;cx.font=(bold?'600 ':'')+size+'px '+F;cx.textAlign=align;cx.fillText(s,x,y);cx.textAlign='left'}
function path(points,col,w=1,dash=[]){if(points.length<2)return;cx.beginPath();cx.moveTo(...points[0]);points.slice(1).forEach(p=>cx.lineTo(...p));cx.strokeStyle=col;cx.lineWidth=w;cx.setLineDash(dash);cx.stroke();cx.setLineDash([])}
function rect(x,y,w,h,c){cx.fillStyle=c;cx.fillRect(x,y,w,h)}
function dot(x,y,r,c){cx.beginPath();cx.arc(x,y,r,0,Math.PI*2);cx.fillStyle=c;cx.fill()}
function curv(x,y,u,v,col,w=1){cx.beginPath();cx.moveTo(x,y);let mid=(u+x)/2;cx.bezierCurveTo(mid,y,mid,v,u,v);cx.strokeStyle=col;cx.lineWidth=w;cx.stroke()}
function tip(){let t=hover||front.find(p=>p.id===selection);$('#notice').hidden=!t;if(t)$('#notice').textContent=t.note}
function leg(items,end){let l=items.map(([a,c])=>'<span><i style="background:'+c+'"></i>'+esc(a)+'</span>').join('')+'<span class="end">'+esc(end)+'</span>';if($('#legend').innerHTML!==l)$('#legend').innerHTML=l}
function grid(w,h){for(let x=6;x<w;x+=12)for(let y=6;y<h;y+=12)rect(x,y,1,1,'#202423')}
function atlas(w,h){const d=data(),p=ph(),rows=Array.isArray(p.routes)?p.routes:[],left=w<620?60:108,right=w-12,top=34,bottom=h-94,rowh=(bottom-top)/7,band=h-57;
const ts=n(src?.now)?src.now:Date.now()/1000;const aligned=win===0, pool=[];for(const row of rows){let a=row.points?.[0];if(!n(a))continue;for(const z of row.points)if(n(z)&&a>=z&&a-z<=60)pool.push(a-z)}
const cap=Math.min(60,Math.max(3,Math.ceil(Math.max(0,...pool)/2)*2));const anchor=ts;const xx=t=>left+(right-left)*(1-(anchor-t)/(win||20)),alignedX=(age,a)=>left+(right-left)*Math.log1p(Math.max(0,a-age)*3)/Math.log1p(cap*3),Y=i=>top+i*rowh;
for(let i=0;i<8;i++){const y=Y(i);path([[left,y],[right,y]],C.grid,1,[2,4]);text(0,y+3,w<620?ST[i][1]:ST[i][2],i===7?C.paper:C.sub,w<620?9:11);rect(left-4,y-2,3,3,C.soft)}
let ticks=aligned?[0,.1,.25,.5,1,2,4,8,16,32,60].filter(t=>t<cap).concat([cap]):[0,1,2,3,4,5,6];let prevX=-999;for(const i of ticks){let x=aligned?alignedX(0,i):left+(right-left)*i/6,lab=aligned?(i===0?'0':i<1?Math.round(i*1000)+' ms':i+' s'):i===6?'NOW':Math.round((i-6)*win/6)+'s';path([[x,top-12],[x,bottom+9]],'#212623',1);if(x-prevX>38||i===(aligned?cap:6)){text(x,12,lab,C.sub,10,x>right-2?'right':i===0?'left':'center');prevX=x}}
let validRows=0,latestId=null,cnt=0,hasProjected=Array.isArray(p.routes);
for(let ri=0;ri<rows.length;ri++){const row=rows[ri];if(!Array.isArray(row.points)||(aligned&&!n(row.points[0])))continue;const pts=row.points.map((age,i)=>n(age)&&age>=0?{x:aligned?(row.points[0]-age<0||row.points[0]-age>cap?-999:alignedX(age,row.points[0])):xx(ts-age),y:Y(i),age}:null);
if(!pts.some((q,i)=>q&&(!aligned||i>0)&&q.x>=left&&q.x<=right))continue;latestId=ri;validRows++}
cx.save();cx.beginPath();cx.rect(left-2,top-10,right-left+5,bottom-top+24);cx.clip();
// Kernel density of measured, linked segments. No random field: each dot requires at
// least one linked pair at this position. No curve/density across missing stages.
if(aligned){const cw=4,ch=3, map=new Map(),dxs=[-3,-2,-1,0,1,2,3], weights=[.08,.22,.47,1,.47,.22,.08];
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
cx.globalAlpha=.25+.63*intensity;rect(left+bx*cw-sz/2,top+by*ch-sz/2,sz,Math.min(1.7,sz),'#b2cd95')}cx.globalAlpha=1}

for(let ri=0;ri<rows.length;ri++){const row=rows[ri];if(!Array.isArray(row.points)||(aligned&&!n(row.points[0])))continue;const current=row.active===true,latest=ri===latestId,hi=current||latest,pts=row.points.map((age,i)=>n(age)&&age>=0?{x:aligned?(row.points[0]-age<0||row.points[0]-age>cap?-999:alignedX(age,row.points[0])):xx(ts-age),y:Y(i),age}:null);
let col=hi?C.green:'#82968a',link=hi?'#b9ed88':aligned?'#526a58':'#82948b';let last=null,gap=false;
pts.forEach((pt,i)=>{if(!pt){gap=true;return}if(pt.x===-999){last=null;gap=true;return}if(last&&!gap)curv(last.x,last.y,pt.x,pt.y,link,hi?2:1.2);
if(last&&gap){cx.setLineDash([2,4]);curv(last.x,last.y,pt.x,pt.y,hi?'#626e53':'#3b4540',1);cx.setLineDash([])}
if(pt.x>=left&&pt.x<=right){cnt++;if(hi){rect(pt.x-4,pt.y-4,8,8,C.base);cx.strokeStyle=col;cx.lineWidth=1;cx.strokeRect(pt.x-3.5,pt.y-3.5,7,7)}else dot(pt.x,pt.y,2.4,col);if(hi)rect(pt.x-1,pt.y-1,3,3,col);front.push({x:pt.x,y:pt.y,id:'t'+ri+'s'+i,note:ST[i][2]+' · '+num(pt.age,' s',2)+' ago · '+pretty(row.outcome)})}gap=false;last=pt})}
cx.restore();
// Independent events carry no turn identifier: show as unconnected density, never inferred links.
let ev=p.recent||[];if(!aligned&&Array.isArray(ev)){const stage={speech_end:0,input_completed:1,token_received:3,tts_started:5,audio_ready:6,playback_started:7,playback_finished:7},bins=new Map();
for(const e of ev){if(!Array.isArray(e)||!n(e[1])||!(e[0] in stage)||e[1]>win)continue;const j=stage[e[0]],b=Math.floor((xx(ts-e[1])-left)/4),k=j+':'+b;bins.set(k,(bins.get(k)||0)+1)}
for(const [k,v] of bins){let [j,b]=k.split(':').map(Number),x=left+b*4+1,y=Y(j);for(let z=0;z<Math.min(5,Math.ceil(Math.log2(v+1)));z++)rect(x,y+5+z*2.7,2,1.8,j===3?'#93a875':'#747e78')}}
text(0,band+9,w<620?'Bins':'Event density',C.sub,10);const bins=p.activity||{};let bw=(right-left)/40;for(let i=0;i<40;i++){let y=band+4;for(let j=0;j<5;j++){let v=bins[LANE[j]]?.[i];if(n(v)&&v>0){const lum=Math.min(1,.17+Math.log2(v+1)*.19);cx.globalAlpha=lum;rect(left+i*bw,y,bw-1.6,4,COLORS[j]);cx.globalAlpha=1}else if(n(v))rect(left+i*bw,y,bw-1.6,4,'#1b201d');y+=5.5}}
text(left,h-5,'−20 s',C.sub,9);text(right,h-5,'now',C.sub,9,'right');
if(!validRows){text((left+right)/2,(top+bottom)/2-12,src?.data?'No measured turns in this window':'No live stage timestamps',C.paper,14,'center');text((left+right)/2,(top+bottom)/2+8,src?.data?(hasProjected?'Older activity is not drawn as current':'Timing history not supplied by this build'):'Waiting for the local server',C.sub,11,'center')}
leg([['Newest',C.green],['Earlier','#82968a'],['Gap','#686f69']],[validRows+' turns',cnt+' marks',aligned?'aligned to speech end · log time':'wall clock'].join('  ·  '))}
function lower(d,w,g){const p=d.pipeline||{},z=d.writer||{},nics=(w.interfaces||[]).filter(n=>n.up),n0=hf?(netSample||{}):{},q=p.tasks||{};let max=Math.max(1024,...history.rx.filter(n),...history.tx.filter(n));
const rate=v=>!n(v)?'—':v>=1048576?(v/1048576).toFixed(1)+' MiB/s':v>=1024?(v/1024).toFixed(1)+' KiB/s':v.toFixed(0)+' B/s';
$('#netSummary').textContent=hf?(n(netId)?'IF '+netId+' · ':'')+nics.length+' links up':'No Windows sample';$('#net').innerHTML=[['RX','rx',n0.rx_bps],['TX','tx',n0.tx_bps]].map(([l,k,v])=>line(l,spark(history[k],max,k==='rx'?C.green:C.cold),rate(v))).join('');let led=Array.isArray(d.led)?d.led:[],dis=d.usb?.lighting?.bound!==true;
$('#lamps').innerHTML=DOC.map((s,i)=>'<span title="'+esc(i+' '+s+': '+(led[i]===1?'command on':led[i]===0?'command off':'unknown'))+'"><i class="'+(led[i]===1?'lit ':'')+(dis?'unsent':'')+'"></i>'+String(i).padStart(2,'0')+'</span>').join('');
$('#writer').textContent=dis?'Link unavailable':n(z.pending_batches)?num(z.pending_batches)+' queued':'Commands';
$('#infer').innerHTML=[['tokens/s',num(p.gen_tok_s,'',1)],['tokens',num(p.gen_tokens)],['tasks',num(q.active_tasks)],['queued chunks',num(q.queued_chunks)]].map(([l,v])=>'<span class="pill"><strong>'+esc(v)+'</strong>'+esc(l)+'</span>').join('');
let peak=history.gpu.filter(n);$('#hostChip').textContent=(g.name?ss(g.name).replace('NVIDIA GeForce ','')+'  ':'')+(peak.length?'3D peak '+num(Math.max(...peak),'%',1):'');$('#hostDetail').innerHTML=[['3D peak',peak.length?Math.max(...peak):null,'%'],['Copy',g.copy,'%']].map(([l,v,u])=>line(l,'<span></span>',num(v,u,1))).join('');}
function redraw(reset=false){if(!cv.isConnected)return;front=[];const b=cv.getBoundingClientRect(),width=Math.round(b.width),h=Math.round(b.height),ratio=Math.min(2,window.devicePixelRatio||1);if(width<10||h<10)return;
if(cv.width!==Math.round(width*ratio)||cv.height!==Math.round(h*ratio)){cv.width=Math.round(width*ratio);cv.height=Math.round(h*ratio)}
cx.setTransform(ratio,0,0,ratio,0,0);rect(0,0,width,h,C.base);grid(width,h);atlas(width,h);tip()}
new ResizeObserver(()=>redraw()).observe(cv);document.addEventListener('visibilitychange',()=>{if(!document.hidden){poll();redraw()}});
setInterval(()=>{$('#clock').textContent=new Date().toLocaleTimeString('en-GB',{hour12:false});if(!document.hidden&&!held)poll()},750);poll();
