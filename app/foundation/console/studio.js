/* Presentation-only controls. Source of truth is the runtime's existing renderers. */
(() => {
  'use strict';
  const one = q => document.querySelector(q), many = q => Array.from(document.querySelectorAll(q));
  const reduced = matchMedia('(prefers-reduced-motion: reduce)'), fine = matchMedia('(hover: hover) and (pointer: fine)');
  const pages = many('[data-workspace-page]'), views = many('.view-nav a');
  const readOnly = document.body.dataset.operatorView === 'status';
  function view() {
    const wanted = location.hash.slice(1);
    const target = readOnly ? 'technical' : pages.find(p=>p.id === wanted)?.id || pages[0]?.id;
    for (const p of pages) {p.hidden=p.id !== target; if(p.id===target&&p.tagName==='DETAILS')p.open=true;}
    for(const a of views){const on=a.hash==='#'+target; if(on)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current'); if(readOnly&&a.hash!=='#technical')a.hidden=true}
    document.body.dataset.screen=target||'';
    if(target==='phone-control')window.dispatchEvent(new Event('resize'));
  }
  window.addEventListener('hashchange',view);view();
  const paper=one('.studio-paper'), sheets=many('.event-inspector,.phone-stage');let request=0,last=0,inside=false,px=0,py=0,x=0,y=0;
  function paint(now){request=0;if(!paper||document.hidden||reduced.matches||!fine.matches)return;
    if(!last||now-last>=35){last=now;const tx=inside?px:innerWidth*(.35+.19*Math.sin(now/8500)),ty=inside?py:innerHeight*(.42+.1*Math.cos(now/7100));x+=(tx-x)*.24;y+=(ty-y)*.24;document.documentElement.style.setProperty('--pointer-x',Math.round(x)+'px');document.documentElement.style.setProperty('--pointer-y',Math.round(y)+'px');for(const sheet of sheets){const box=sheet.getBoundingClientRect();if(box.width&&box.height){sheet.style.setProperty('--local-x',Math.round(x-box.left)+'px');sheet.style.setProperty('--local-y',Math.round(y-box.top)+'px')}}}
    if(!inside||Math.abs(x-px)+Math.abs(y-py)>.6)request=requestAnimationFrame(paint)}
  function move(){if(!request&&!reduced.matches&&fine.matches&&!document.hidden)request=requestAnimationFrame(paint)}
  window.addEventListener('pointermove',ev=>{if(ev.pointerType==='touch')return;px=ev.clientX;py=ev.clientY;inside=true;move()},{passive:true});document.documentElement.addEventListener('pointerleave',()=>{inside=false;move()});document.addEventListener('visibilitychange',()=>{cancelAnimationFrame(request);request=0;move()});reduced.addEventListener('change',move);fine.addEventListener('change',move);move();

  // Columns measured on the source brand lockup. Animate only the original ink, not a substitute font.
  const link=one('.brand-link'),brand=one('.brand-banner');
  if(link&&brand){const bands=[[715,760],[766,805],[810,848],[852,892],[897,904],[909,948],[953,959],[965,1002],[1008,1015],[1017,1103],[1107,1142]];
    const roll=()=>{if(reduced.matches||!fine.matches||!brand.complete||brand.naturalWidth!==1158||link.querySelector('canvas'))return;
      const cv=document.createElement('canvas');cv.className='brand-ink';cv.setAttribute('aria-hidden','true');cv.width=1158;cv.height=124;link.append(cv);const ctx=cv.getContext('2d');if(!ctx){cv.remove();return}const start=performance.now();
      function tick(now){const t=now-start;ctx.clearRect(0,0,1158,124);ctx.drawImage(brand,0,0);for(let i=0;i<bands.length;i++){const f=Math.max(0,Math.min(1,(t-i*12)/260));if(!(f>0&&f<1))continue;const [a,b]=bands[i],sw=b-a+1,swing=Math.round(124*(.5-.5*Math.cos(Math.PI*f)));ctx.save();ctx.beginPath();ctx.rect(a,0,sw,124);ctx.clip();ctx.fillStyle='#fff';ctx.fillRect(a,0,sw,124);ctx.drawImage(brand,a,0,sw,124,a,-swing,sw,124);ctx.drawImage(brand,a,0,sw,124,a,124-swing,sw,124);ctx.restore()}if(t<410&&!document.hidden&&!reduced.matches)requestAnimationFrame(tick);else cv.remove()}requestAnimationFrame(tick)};
    link.addEventListener('pointerenter',roll);link.addEventListener('focus',roll)}

  const sf=one('#settings-find'),fields=one('#operator-settings-fields');
  if(sf&&fields){const apply=()=>{const q=sf.value.trim().toLocaleLowerCase('ru');let count=0;for(const group of fields.querySelectorAll('fieldset')){let n=0;for(const row of group.querySelectorAll('.operator-setting')){const show=!q||row.textContent.toLocaleLowerCase('ru').includes(q)||group.querySelector('legend')?.textContent.toLocaleLowerCase('ru').includes(q);row.hidden=!show;if(show)n++}group.hidden=!n;count+=n}one('#settings-find-count').textContent=q?(count?'Найдено: '+count:'Ничего не найдено'):''};sf.addEventListener('input',apply);new MutationObserver(apply).observe(fields,{childList:true});apply()}
  const stage=one('#phone-stage'),vc=one('#view-controls');
  if(stage&&vc){const controls=['y','x','z'].map(a=>one('#view-'+a));const set=()=>{const [y,x,z]=controls.map(el=>Number(el.value));['y','x','z'].forEach((a,i)=>one('#view-'+a+'-value').textContent=controls[i].value+(a==='z'?'%':'°'));stage.dispatchEvent(new CustomEvent('mishka-view',{detail:{rotationX:x*Math.PI/180,rotationY:y*Math.PI/180,zoom:z/100}}))};controls.forEach(i=>i.addEventListener('input',set));one('#view-reset').addEventListener('click',()=>{controls.forEach((c,i)=>c.value=[0,0,100][i]);set()});const available=()=>vc.hidden=stage.dataset.renderer!=='three'||!stage.querySelector('canvas');new MutationObserver(available).observe(stage,{attributes:true,attributeFilter:['data-renderer'],childList:true});available()}

  const feed=one('#operator-journal-feed'),tracks=one('#event-tracks');
  if(!feed||!tracks||readOnly)return;
  const labels=['Речь','Трубка и кнопки','Сценарий'];
  const which=r=>r.querySelector('.operator-row-quote')||r.dataset.kind==='playback'?0:r.dataset.kind==='input'?1:2;
  const caption=r=>r.querySelector('.operator-row-quote')?.textContent||r.querySelector('.operator-row-title')?.textContent||'Событие';
  const time=r=>r.querySelector('time')?.textContent||'';
  const epoch=r=>new Date(r.querySelector('time')?.dateTime).getTime()||0;
  const detailOf=r=>Array.from(r.querySelectorAll('.operator-journal-fields dt')).map(dt=>dt.textContent+': '+(dt.nextElementSibling?.textContent||'')).join(' · ');
  const getRows=()=>Array.from(feed.children);
  let rows=[],selected=null,follow=true,stamp='',first=null;
  let ticks=new WeakMap(),loTime=0,hiTime=0;
  const firstText=()=>loTime, xmax=()=>hiTime;
  const pct=r=>{const range=hiTime-loTime;return range>0?Math.max(0,Math.min(100,((ticks.get(r)??loTime)-loTime)*100/range)):0};
  function inspect(i,moveRow=false){
    const row=rows[i];selected=row||null;
    const who=one('#event-speaker'),quote=one('#event-quote'),d=one('#event-detail'),ts=one('#event-time'),pos=one('#event-position');
    one('#event-prev').disabled=!row||i===0;one('#event-next').disabled=!row||i===rows.length-1;
    one('#event-follow').setAttribute('aria-pressed',String(follow));one('#event-follow').textContent=follow?'Слежу за репликами':'Следить за репликами';
    if(!row){who.textContent='Сеанс';quote.textContent='Пока нет событий';d.textContent='Лента и дорожки появятся после первого события.';ts.textContent='';pos.textContent='—';return}
    const sender=row.querySelector('.operator-row-head .badge')?.textContent||'Событие';who.textContent=sender;quote.textContent=caption(row);d.textContent=detailOf(row)||row.querySelector('.operator-row-detail:not([hidden])')?.textContent||'';ts.textContent=time(row)+' МСК';pos.textContent=(i+1)+' / '+rows.length;
    for(const r of rows){r.dataset.selected=String(r===row);r.tabIndex=r===row?0:-1}
    const cursor=one('#event-playhead');if(cursor)cursor.style.left=pct(row)+'%';
    if(moveRow){window.mishkaRevealJournalRow?.(+row.dataset.sequence);const top=row.offsetTop-feed.offsetTop;if(row.offsetTop>=0&&(top<feed.scrollTop||top+row.offsetHeight>feed.scrollTop+feed.clientHeight)){const rr=row.getBoundingClientRect(),ff=feed.getBoundingClientRect();feed.scrollTop+=rr.top-ff.top-feed.clientHeight/2+rr.height/2}}
  }
  function select(index,scroll=true){if(index<0||index>=rows.length)return;follow=false;inspect(index,scroll)}
  function chart(){tracks.replaceChildren();if(!rows.length){one('#track-length').textContent='Нет событий';return}
    const elapsed=Math.max(0,Math.round((xmax()-firstText())/1000));one('#track-length').textContent=Math.floor(elapsed/60)+':'+String(elapsed%60).padStart(2,'0')+' между первым и последним событием';
    const scale=document.createElement('div');scale.className='time-scale';scale.setAttribute('aria-hidden','true');for(let i=0;i<5;i++){const t=document.createElement('span');const s=Math.round(elapsed*i/4);t.textContent=Math.floor(s/60)+':'+String(s%60).padStart(2,'0');scale.append(t)}tracks.append(scale);
    const lanes=document.createElement('div');lanes.className='lanes';const cursor=document.createElement('i');cursor.id='event-playhead';cursor.setAttribute('aria-hidden','true');
    const groups=[new Map(),new Map(),new Map()];rows.forEach((r,idx)=>{const index=Math.round(pct(r)*.52),g=groups[which(r)];if(!g.has(index))g.set(index,[]);g.get(index).push(idx)});
    labels.forEach((name,li)=>{const lane=document.createElement('div');lane.className='lane';lane.dataset.lane=li;const title=document.createElement('span');title.className='lane-name';title.textContent=name;const marks=document.createElement('div');marks.className='marks';for(const indices of groups[li].values()){const b=document.createElement('button');b.type='button';b.className='mark';b.style.left=pct(rows[indices[0]])+'%';const q=rows[indices[0]];b.title=name+' · '+time(q)+' · '+caption(q);b.setAttribute('aria-label',b.title+(indices.length>1?' · событий: '+indices.length:''));b.tabIndex=-1;b.dataset.many=String(indices.length>1);b.addEventListener('click',()=>{const ci=indices.indexOf(rows.indexOf(selected));select(indices[(ci+1)%indices.length])});marks.append(b)}lane.append(title,marks);lanes.append(lane)});
    const overlay=document.createElement('div');overlay.className='playhead-layer';overlay.append(cursor);lanes.append(overlay);tracks.append(lanes);
  }
  function sync(force=false){rows=getRows();const times=rows.map(r=>{let n=ticks.get(r);if(n===undefined){n=epoch(r);ticks.set(r,n)}return n});loTime=times.length?Math.min(...times):0;hiTime=times.length?Math.max(...times):0;if(!rows.includes(first)){follow=true;first=rows[0]||null}const key=rows.map(r=>r.dataset.sequence+'@'+ticks.get(r)+':'+r.dataset.kind).join('|');if(force||key!==stamp){stamp=key;chart()}let i=rows.indexOf(selected);if(follow||i<0){i=rows.findLastIndex(r=>r.querySelector('.operator-row-quote'));if(i<0)i=rows.length-1}inspect(i)}
  for(const [id,delta] of [['#event-prev',-1],['#event-next',1]])one(id).addEventListener('click',()=>select(rows.indexOf(selected)+delta));
  one('#event-follow').addEventListener('click',()=>{follow=!follow;sync()});
  feed.addEventListener('click',e=>{const r=e.target.closest('li[data-sequence]');if(r)select(rows.indexOf(r),false)});
  feed.addEventListener('keydown',e=>{const i=rows.indexOf(e.target.closest('li'));if(i<0)return;if(e.key==='Enter'||e.key===' '){e.preventDefault();select(i,false)}else if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();let next=i;do{next+=e.key==='ArrowDown'?1:-1}while(rows[next]?.hidden);if(rows[next]){select(next,false);rows[next].focus()}}});
  window.mishkaShowRecord=seq=>{if(location.hash!=='#session')location.hash='session';view();select(rows.findIndex(r=>+r.dataset.sequence===seq))};
  new MutationObserver(()=>sync()).observe(feed,{childList:true});window.addEventListener('pagehide',()=>{rows=[];selected=null;first=null;stamp='';chart();inspect(-1)});sync(true);
})();