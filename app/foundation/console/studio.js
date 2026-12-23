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
  const paper=one('.studio-paper'), sheets=many('.event-inspector,.phone-stage,.dial-side,.listen-room');let request=0,last=0,inside=false,px=0,py=0,x=0,y=0;
  function paint(now){request=0;if(!paper||document.hidden||reduced.matches||!fine.matches)return;
    if(!last||now-last>=35){last=now;const tx=inside?px:innerWidth*(.35+.19*Math.sin(now/8500)),ty=inside?py:innerHeight*(.42+.1*Math.cos(now/7100));x+=(tx-x)*.24;y+=(ty-y)*.24;document.documentElement.style.setProperty('--pointer-x',Math.round(x)+'px');document.documentElement.style.setProperty('--pointer-y',Math.round(y)+'px');for(const sheet of sheets){const box=sheet.getBoundingClientRect();if(box.width&&box.height){sheet.style.setProperty('--local-x',Math.round(x-box.left)+'px');sheet.style.setProperty('--local-y',Math.round(y-box.top)+'px')}}}
    if(!inside||Math.abs(x-px)+Math.abs(y-py)>.6)request=requestAnimationFrame(paint)}
  function move(){if(!request&&!reduced.matches&&fine.matches&&!document.hidden)request=requestAnimationFrame(paint)}
  window.addEventListener('pointermove',ev=>{if(ev.pointerType==='touch')return;px=ev.clientX;py=ev.clientY;inside=true;move()},{passive:true});document.documentElement.addEventListener('pointerleave',()=>{inside=false;move()});document.addEventListener('visibilitychange',()=>{cancelAnimationFrame(request);request=0;move()});reduced.addEventListener('change',move);fine.addEventListener('change',move);move();

  const sf=one('#settings-find'),fields=one('#operator-settings-fields');
  if(sf&&fields){
    const scope=one('#settings-scope'),apply=()=>{
      const q=sf.value.trim().toLocaleLowerCase('ru'),kind=scope.value;let count=0;
      for(const group of fields.querySelectorAll('fieldset')){let n=0;const name=group.querySelector('legend')?.textContent.toLocaleLowerCase('ru')||'';
        for(const row of group.querySelectorAll('.operator-setting')){
          const show=(!q||row.textContent.toLocaleLowerCase('ru').includes(q)||name.includes(q))&&(kind==='all'||row.querySelector('.operator-setting-state')?.dataset.state===kind);
          row.hidden=!show;if(show)n++;
        }group.hidden=!n;count+=n;
      }one('#settings-find-count').textContent=q||kind!=='all'?(count?'Найдено: '+count:'Ничего не найдено'):'';
    };sf.addEventListener('input',apply);scope.addEventListener('change',apply);
    new MutationObserver(apply).observe(fields,{childList:true,subtree:true,attributes:true,attributeFilter:['data-state']});apply();}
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
  // The keymap is a reader, never a stand input. All seven hit areas use the physical layout.
  const svgNS='http://www.w3.org/2000/svg',map=one('#key-map'),utter=one('#utterances'),keyNodes=new Map();
  let activeDial=null,dialSequence=null,manualKey=null,dialogStamp='';
  function svgEl(tag,attrs){const n=document.createElementNS(svgNS,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,v));return n}
  const keys=[[1,72,134,25],[2,99,70,21],[3,149,51,22],[4,199,71,22],[5,240,100,21],[6,140,132,27],[7,191,136,26]];
  if(map){for(const [n,x,y,r] of keys){const g=svgEl('g',{transform:'translate('+x+' '+y+')',tabindex:'0',role:'button','aria-label':'История кнопки '+n});g.dataset.key=n;
    const shape=n<6?svgEl('circle',{r}):svgEl('path',{d:n===6?'M-21 -29Q3 -44 20 -29Q27 -17 23 10L20 30Q17 44 -1 39Q-29 31 -28 3Q-28 -18 -21 -29Z':'M14 -29Q-3 -37 -18 -27Q-29 -14 -22 14L-15 33Q-9 42 5 35Q29 23 27 1Q25 -20 14 -29Z'});const text=svgEl('text',{'text-anchor':'middle',y:'6'});text.textContent=n;
    const title=svgEl('title',{});title.textContent='История кнопки '+n;g.append(title,shape,text);g.addEventListener('click',()=>{manualKey=n;handsetPicked=false;renderMap()});g.addEventListener('keydown',e=>{if(e.key===' '||e.key==='Enter'){e.preventDefault();manualKey=n;handsetPicked=false;renderMap()}});map.append(g);keyNodes.set(n,g)}}
  const hook=one('#map-hook');let handsetPicked=false;
  function showHook(){handsetPicked=true;manualKey=null;renderMap()}
  hook?.addEventListener('click',showHook);hook?.addEventListener('keydown',e=>{if(e.key===' '||e.key==='Enter'){e.preventDefault();showHook()}});
  const outputField=(r,key)=>[...r.querySelectorAll('dt')].find(x=>x.textContent===key)?.nextElementSibling?.textContent||'';
  function renderMap(){if(!map)return;const hookRow=rows.filter(r=>r.dataset.handset).at(-1);hook.dataset.up=hookRow?String(hookRow.dataset.handset==='up'):'unknown';hook.dataset.selected=String(handsetPicked);
    if(handsetPicked){activeDial=null;dialSequence=hookRow?+hookRow.dataset.sequence:null;keyNodes.forEach(g=>{g.dataset.active='false';g.setAttribute('aria-pressed','false')});one('#dial-caption').textContent='Трубка';one('#dial-status').textContent=hookRow?(hookRow.dataset.handset==='up'?'Подняли':'Положили')+' · '+time(hookRow):'Положений трубки в журнале нет.';one('#dial-source').hidden=!hookRow;return}
    const presses=rows.filter(r=>r.dataset.key&&r.dataset.edge!=='released'),last=presses.at(-1),n=manualKey||Number(last?.dataset.key)||null;const matching=presses.filter(r=>+r.dataset.key===n),event=matching.at(-1);activeDial=n;dialSequence=event?Number(event.dataset.sequence):null;keyNodes.forEach((g,key)=>{g.dataset.active=String(n===key);g.setAttribute('aria-pressed',String(n===key))});one('#dial-caption').textContent=manualKey?'Выбрана '+n:last?'Последняя: '+n:'';
    one('#dial-status').textContent=event?(matching.length===1?'Одно нажатие':('Нажатий: '+matching.length))+' · '+time(event):n?'На кнопку '+n+' ещё не нажимали.':'Нажатий ещё не было.';
    one('#dial-source').hidden=!event;}
  one('#dial-source')?.addEventListener('click',()=>{if(dialSequence!==null)window.mishkaShowRecord(dialSequence)});
  function discourse(force=false){if(!utter)return;const mode=one('#operator-mode')?.textContent||'',latestGame=rows.filter(r=>r.dataset.kind==='game').at(-1),gm=latestGame&&outputField(latestGame,'Игра');const h=one('#workspace-name');if(h)h.textContent=location.hash&&location.hash!=='#listen'?'Сеанс':mode==='Режим: Игра'&&gm?(gm==='Слова'?'Игра в слова':'Игра: '+gm):'Сеанс';const items=rows.filter(r=>r.querySelector('.operator-row-quote')||r.dataset.gamePrompt).slice(-8),key=items.map(r=>r.dataset.sequence+'|'+epoch(r)+'|'+r.textContent).join('~');
    if(!force&&key===dialogStamp)return;dialogStamp=key;
    utter.replaceChildren(...items.map(r=>{const li=document.createElement('li'),q=document.createElement('button'),meta=document.createElement('span'),txt=document.createElement('span'),ts=document.createElement('time');q.type='button';q.className='utter-row';let speaker=r.querySelector('.operator-row-head .badge')?.textContent||'Реплика';const game=Boolean(r.dataset.gamePrompt);if(game)speaker='Вопрос игры';const role=game?'game':speaker==='Мишка'?'bear':'child';li.dataset.voice=role;meta.className='voice-label';const inputTitle=r.querySelector('.operator-row-title')?.textContent||'';meta.textContent=role==='child'?(inputTitle==='Текстовый ввод'?'Ребёнок · текст':speaker+' · распознано'):speaker;txt.className='voice-text';txt.textContent=game?r.dataset.gamePrompt:caption(r);ts.textContent=time(r);ts.dateTime=r.querySelector('time')?.dateTime||'';q.title='Открыть исходное событие';q.append(meta,txt,ts);q.addEventListener('click',()=>window.mishkaShowRecord(+r.dataset.sequence));li.append(q);return li}));one('#no-utterances').hidden=items.length>0;
    if(items.length>3)utter.scrollTop=utter.scrollHeight;}
  function sync(force=false){rows=getRows();const times=rows.map(r=>{let n=ticks.get(r);if(n===undefined){n=epoch(r);ticks.set(r,n)}return n});loTime=times.length?Math.min(...times):0;hiTime=times.length?Math.max(...times):0;if(!rows.includes(first)){follow=true;first=rows[0]||null;manualKey=null;handsetPicked=false}const key=rows.map(r=>r.dataset.sequence+'@'+ticks.get(r)+':'+r.dataset.kind).join('|');if(force||key!==stamp){stamp=key;chart();renderMap();discourse(force)}let i=rows.indexOf(selected);if(follow||i<0){i=rows.findLastIndex(r=>r.querySelector('.operator-row-quote'));if(i<0)i=rows.length-1}inspect(i)}
  for(const [id,delta] of [['#event-prev',-1],['#event-next',1]])one(id).addEventListener('click',()=>select(rows.indexOf(selected)+delta));
  one('#event-follow').addEventListener('click',()=>{follow=!follow;sync()});
  feed.addEventListener('click',e=>{const r=e.target.closest('li[data-sequence]');if(r)select(rows.indexOf(r),false)});
  feed.addEventListener('keydown',e=>{const i=rows.indexOf(e.target.closest('li'));if(i<0)return;if(e.key==='Enter'||e.key===' '){e.preventDefault();select(i,false)}else if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();let next=i;do{next+=e.key==='ArrowDown'?1:-1}while(rows[next]?.hidden);if(rows[next]){select(next,false);rows[next].focus()}}});
  window.mishkaShowRecord=seq=>{if(location.hash!=='#session')location.hash='session';view();select(rows.findIndex(r=>+r.dataset.sequence===seq))};
  window.addEventListener('hashchange',()=>discourse());new MutationObserver(()=>discourse()).observe(one('#operator-mode'),{childList:true});
  new MutationObserver(()=>sync()).observe(feed,{childList:true});window.addEventListener('pagehide',()=>{rows=[];selected=null;first=null;stamp='';manualKey=null;dialogStamp='';chart();renderMap();discourse(true);inspect(-1)});sync(true);
})();