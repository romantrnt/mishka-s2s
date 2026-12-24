'use strict';
// Exercise the real CSS cascade with synthetic named states. No API or device access.
const assert=require('node:assert/strict'),fs=require('node:fs/promises'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_CORE||'playwright-core');
const root=path.resolve('app/foundation/console');
const samples=[
 ['.led-element.off','.led-element-kind'],['.led-element.on','.led-element-state'],['.led-element.unknown','.led-element-id'],
 ['.live-metrics>span','b'],['.live-dialogue-summary>span'],['.dialogue-feed'],['.dialogue-entry.user'],['.dialogue-entry.assistant'],
 ['.dialogue-entry.fallback'],['.operator-journal-error'],['.operator-settings-conflict'],['.operator-settings-error'],
 ['.status-pill[data-state=disconnected]'],['.badge[data-tone=urgent]'],['.badge[data-tone=notice]'],
 ['#operator-alert','h2','urgent'],['#operator-alert','h2','provisional']
];
const components='<div class="led-elements">'+['on','off','unknown'].map(s=>'<div class="led-element '+s+'"><span class="led-element-id">0</span><span class="led-element-kind">Digit</span><span class="led-element-state">'+s+'</span></div>').join('')+
 '</div><div class="live-metrics"><span><b>42</b></span></div><div class="live-dialogue-summary"><span>Ready</span></div><div class="dialogue-feed">Events</div>'+
 ['user','assistant','fallback'].map(s=>'<div class="dialogue-entry '+s+'">Event</div>').join('')+
 '<p class="operator-journal-error">Offline</p><p class="operator-settings-conflict">Draft conflict</p><p class="operator-settings-error">Settings unavailable</p>'+
 '<span class="status-pill" data-state="disconnected">Disconnected</span><span class="badge" data-tone="urgent">Urgent</span><span class="badge" data-tone="notice">Notice</span>'+
 '<section id="operator-alert" class="panel operator-alert" data-active="true"><div class="operator-alert-head"><h2 id="operator-alert-title">Check</h2></div></section>'+
 '<form class="operator-settings-panel"><button type="button" class="primary-button" id="operator-settings-save" disabled>Save</button></form>';
(async()=>{const browser=await chromium.launch({executablePath:process.env.CHROMIUM||'/usr/bin/chromium',args:['--disable-dev-shm-usage','--disable-background-networking']});try{
 const page=await browser.newPage();await page.route('**/*',r=>r.abort());let total=0;
 for(const classic of [true,false]){
  const dir=classic?path.join(root,'classic'):root;
  const css=await Promise.all(['console.css','phone.css','operator.css','operator-settings.css',...classic?[]:['clinic.css','cad-v9.css']].map(f=>fs.readFile(path.join(dir,f),'utf8')));
  css.push(await fs.readFile(path.join(root,'edition.css'),'utf8'));
  for(const theme of ['light','dark']){
   await page.setContent('<html '+(classic?'data-classic-edition ':'')+'data-clinic-theme="'+theme+'"><head><style>'+css.join('\n')+'</style></head><body data-phone="true"><main class="'+(classic?'':'clinic-desk clinical-workspace')+'"><div class="phone-diagnostics-disclosure"><div class="phone-diagnostics-grid">'+components+'</div></div></main></body></html>');
   const values=await page.evaluate(samples=>{
    const rgb=s=>(s.match(/[\d.]+/g)||[]).map(Number);
    const lum=c=>c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
    const surface=el=>{for(let p=el;p;p=p.parentElement){const c=rgb(getComputedStyle(p).backgroundColor);if(c.length===3||c[3]>=.95)return c;}return [255,255,255]};
    return samples.map(([selector,child,level])=>{const el=document.querySelector(selector);if(level)el.dataset.level=level;const fg=lum(rgb(getComputedStyle(child?el.querySelector(child):el).color)),bg=lum(surface(el));
      return {selector,bg,contrast:(Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05)};});
   },samples);
   for(const v of values){
    // Classic preserves the original light appearance. In dark mode no alert, diagnostic or LED card should turn white.
    if(theme==='dark'){assert(v.bg<.28,JSON.stringify({classic,theme,...v}));assert(v.contrast>=4.5,JSON.stringify({classic,theme,...v}));}
    else if(v.selector==='.led-element.off')assert(v.bg>.72);
    total++;
   }
   if(!classic&&theme==='dark'){
    const [disabled,enabled]=await page.locator('#operator-settings-save').evaluate(e=>{const first=getComputedStyle(e).backgroundColor;e.disabled=false;return[first,getComputedStyle(e).backgroundColor]});assert.notEqual(disabled,enabled);
   }
  }
 }
 console.log('PASS:',total,'resolved surfaces, dark contrast ≥4.5 on labelled samples, disabled/active affordances');
}finally{await browser.close()}})().catch(e=>{console.error(e);process.exitCode=1});
