/* One static dot tile and a masked copy; no idle animation or data collection. */
(()=>{const root=document.documentElement, fine=matchMedia('(hover:hover) and (pointer:fine)'),reduce=matchMedia('(prefers-reduced-motion: reduce)');let raf=0,x=0,y=0;
function clear(){cancelAnimationFrame(raf);raf=0;root.removeAttribute('data-paper-lit')}
function render(){raf=0;if(!fine.matches||reduce.matches||document.hidden)return clear();root.style.setProperty('--paper-x',x+'px');root.style.setProperty('--paper-y',y+'px');root.dataset.paperLit=''}
document.addEventListener('pointermove',e=>{if(e.pointerType==='touch'||!fine.matches||reduce.matches)return;x=e.clientX;y=e.clientY;if(!raf)raf=requestAnimationFrame(render)},{passive:true});document.addEventListener('pointerout',e=>{if(!e.relatedTarget)clear()},{passive:true});document.addEventListener('visibilitychange',clear);window.addEventListener('blur',clear);fine.addEventListener('change',clear);reduce.addEventListener('change',clear)})();

/* Locally filter only the already rendered, authorized records. Nothing is retained. */
(()=>{const norm=s=>s.toLocaleLowerCase('ru').replace(/ё/g,'е').trim();function bind(inputId,listId,rowSelector,outId,groups){
const input=document.getElementById(inputId),list=document.getElementById(listId),status=document.getElementById(outId);if(!input||!list||!status)return;
let pending=false;function apply(){pending=false;const q=norm(input.value),rows=[...list.querySelectorAll(rowSelector)];let n=0;for(const row of rows){const ok=!q||norm(row.textContent).includes(q);row.toggleAttribute('data-find-hidden',!ok);n+=+ok}
if(groups)for(const group of list.querySelectorAll('fieldset'))group.toggleAttribute('data-find-hidden',(!group.querySelector(rowSelector+':not([data-find-hidden])')&&!!q));
const msg=q?(n?'Найдено: '+n:'Ничего не найдено'):'';if(status.textContent!==msg)status.textContent=msg;}
const schedule=()=>{if(!pending){pending=true;queueMicrotask(apply)}};input.addEventListener('input',apply);input.addEventListener('keydown',e=>{if(e.key==='Escape'){e.preventDefault();input.value='';apply()}});new MutationObserver(schedule).observe(list,{childList:true,subtree:true,characterData:true});apply()}
bind('journal-find','operator-journal-feed',':scope > li','journal-find-status',false);bind('settings-find','operator-settings-fields','.operator-setting','settings-find-status',true)})();
