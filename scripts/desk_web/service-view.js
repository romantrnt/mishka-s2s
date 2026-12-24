'use strict';
// Consumer only: the owner-side ServiceLog reader supplies strictly projected safe rows.
// Never fetch raw stdout, accept a path, inject log HTML, or infer timestamps of un-timestamped lines.
(()=>{
const box=document.querySelector('#serviceRows'),followBtn=document.querySelector('#logFollow'),status=document.querySelector('#logState'),foot=document.querySelector('#logDropped');
let follow=true,lastKey='',lastGeneration=null,lastSeq=null,currentLog=null,query='';
const expand=document.querySelector('#logExpand'),pane=box.closest('.service-log'),search=document.querySelector('#logSearch');
function expanded(state){pane.classList.toggle('expanded',state);expand.setAttribute('aria-pressed',String(state));expand.textContent=state?'↙':'↗';expand.setAttribute('aria-label',state?'Close expanded service log':'Expand service log');pane.querySelector('.logSearch').hidden=!state;if(!state&&query){search.value='';query='';lastKey='';render(currentLog)}if(state&&follow)box.scrollTop=box.scrollHeight}
expand.addEventListener('click',()=>expanded(!pane.classList.contains('expanded')));search.addEventListener('input',()=>{query=search.value.toLowerCase();lastKey='';render(currentLog)});document.addEventListener('keydown',e=>{if(e.key==='Escape'&&pane.classList.contains('expanded'))expanded(false)});
const levels={INFO:'I',WARNING:'W',ERROR:'E',CRITICAL:'!',DEBUG:'D',UNKNOWN:'·'};
function setFollow(v){follow=v;followBtn.setAttribute('aria-pressed',String(v));followBtn.textContent=v?'Follow ↓':'Paused';if(v)box.scrollTop=box.scrollHeight;}
followBtn.addEventListener('click',()=>setFollow(!follow));box.addEventListener('scroll',()=>{if(box.scrollHeight-box.scrollTop-box.clientHeight>14&&follow)setFollow(false)},{passive:true});
function stamp(row){const t=Number.isFinite(row.source_unix)?row.source_unix:row.observed_unix;return Number.isFinite(t)?(Number.isFinite(row.source_unix)?'':'~')+new Date(t*1000).toLocaleTimeString('en-GB',{hour12:false}):'—'}
function render(log){currentLog=log;const current=log&&typeof log==='object'?log:null,valid=current&&['live','catching_up'].includes(current.state);
 status.textContent=current?.state==='live'?'safe tail '+(Array.isArray(current.rows)?current.rows.length:0):current?.state==='catching_up'?'catching up':current?.state==='not_installed'?'not installed':'unavailable';status.dataset.offline=String(!valid);
 foot.textContent=current?['filtered '+(Number.isFinite(current.filtered)?current.filtered:'—'),'skipped '+(Number.isFinite(current.skipped_bytes)?current.skipped_bytes:'—')+'B','rotations '+(Number.isFinite(current.rotations)?current.rotations:'—')].join('  '):'';
 if(!valid){if(lastKey!=='unavailable:'+status.textContent){box.replaceChildren();let msg=document.createElement('p');msg.className='missing';msg.textContent='Safe service output not available.';box.append(msg)}lastKey='unavailable:'+status.textContent;return}
 const rows=Array.isArray(current.rows)?current.rows.slice(-180).filter(r=>r&&Number.isFinite(r.seq)&&typeof r.message==='string'&&r.message.length<=2048&&Object.hasOwn(levels,r.severity)&&(!query||r.message.toLowerCase().includes(query)||r.severity.toLowerCase().includes(query))):[],key=String(current.generation)+':'+rows.length+':'+rows.at(-1)?.seq;
 if(lastKey===key+query)return;
 let prevY=box.scrollTop,oldSeq=box.children[0]?.dataset.seq;
 if(lastGeneration!==current.generation){lastSeq=null;lastGeneration=current.generation;}
 const f=document.createDocumentFragment();
 for(const row of rows){const div=document.createElement('div');div.className='log-row';div.dataset.severity=row.severity;div.dataset.seq=String(row.seq);
 const time=document.createElement('time');time.textContent=stamp(row);time.title=Number.isFinite(row.source_unix)?'Source timestamp':'~ Observer timestamp only';
 const sev=document.createElement('span');sev.className='log-sev';sev.textContent=levels[row.severity];sev.title=row.severity;
 const msg=document.createElement('span');msg.className='log-message';msg.textContent=row.message;
 div.append(time,sev,msg);f.append(div)}
 if(!rows.length){const p=document.createElement('p');p.className='missing';p.textContent='Waiting for permitted operational output.';f.append(p)}
 box.replaceChildren(f);if(follow)box.scrollTop=box.scrollHeight;else if(oldSeq){const original=box.querySelector('[data-seq="'+oldSeq+'"]');if(original)box.scrollTop=prevY+original.offsetTop-box.offsetTop;else box.scrollTop=prevY}
 lastKey=key+query;lastSeq=rows.at(-1)?.seq??null;
}
window.refreshServiceLog=render;render(null);
})();
