'use strict';
// Run against a local build, never against a stand: the browser has no network.
// Supply PLAYWRIGHT_CORE + CHROMIUM when Playwright is installed outside Node's path.
const assert=require('node:assert/strict'),fs=require('node:fs/promises'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_CORE||'playwright-core');
const root=process.env.MISHKA_UI_ASSETS||path.resolve('app/foundation/console'),origin='https://workspace.invalid';
const first=Date.UTC(2026,0,1,11,45);
let rows=Array.from({length:160},(_,i)=>({sequence:i+1,at:new Date(first+1000*i).toISOString(),kind:'input',source:'voice',recognized:true,text:'Проверка '+i}));
rows.push({kind:'decision',sequence:161,at:new Date(first+160000).toISOString(),action:'SpeechReceived',accepted:true,reason:'help_requested'});
let mode='session',journalReads=0;
const mime={'.html':'text/html','.js':'application/javascript','.css':'text/css','.json':'application/json','.webp':'image/webp','.svg':'image/svg+xml','.woff2':'font/woff2'};
(async()=>{
 const b=await chromium.launch({executablePath:process.env.CHROMIUM||'/usr/bin/chromium',headless:true,args:['--disable-dev-shm-usage','--disable-background-networking']});
 try{
 const c=await b.newContext({serviceWorkers:'block'}),a=await c.newPage(),errors=[];
 await c.addInitScript(()=>{const Native=Intl.DateTimeFormat;window.__formats=0;Intl.DateTimeFormat=new Proxy(Native,{construct(target,args){window.__formats++;return Reflect.construct(target,args)}})});
 await c.route('**/*',async r=>{
  const u=new URL(r.request().url());if(u.origin!==origin)return r.abort();
  if(u.pathname==='/stand/operator/session-journal'){journalReads++;return r.fulfill({json:{mode,visit_id:'qa',events:mode==='off'?[]:rows}})}
  if(u.pathname==='/stand/operator')return r.fulfill({json:{cursor:0,stream:'qa',items:[],mode:'dialogue',health:{},sampled_at:Date.now()/1000}});
  if(u.pathname==='/stand/operator/manual')return r.fulfill({status:503,body:''});
  if(u.pathname.startsWith('/console')){const name=u.pathname==='/console'?'index.html':u.pathname==='/console/operator'?'operator.html':u.pathname.slice(9);
   if(name.includes('..')||name.startsWith('/'))return r.abort();
   try{let data=await fs.readFile(path.join(root,name));if(name==='operator.html'&&u.searchParams.get('viewer')==='1')data=data.toString().replace('<body class="operator-console">','<body class="operator-console" data-operator-view="status">');return r.fulfill({body:data,contentType:mime[path.extname(name)]||'application/octet-stream'})}catch{}}
  return r.fulfill({status:404,body:''});
 });
 a.on('pageerror',e=>errors.push(String(e)));
 await a.goto(origin+'/console/operator#dialog');await a.waitForFunction(()=>document.querySelectorAll('.turn.child').length===160);
 const initialFormats=await a.evaluate(()=>window.__formats);
 // UI-only health notifications must not allocate ICU objects for every row on every tick.
 await a.evaluate(async()=>{for(let i=0;i<8;i++){window.dispatchEvent(new Event('clinic-data'));await new Promise(r=>requestAnimationFrame(r))}});
 const idleFormats=await a.evaluate(()=>window.__formats)-initialFormats;
 console.log(JSON.stringify({fixtureRows:rows.length,healthNotifications:8,initialFormats,additionalFormats:idleFormats}));
 if(process.env.MISHKA_UI_BENCH_ONLY)return;
 assert(idleFormats<10,'unchanged journal reformatted on health notifications');
 const tabs=a.locator('.clinic-panes button');await tabs.nth(1).click();assert.equal(new URL(a.url()).hash,'#journal');
 await a.reload();await a.waitForFunction(()=>document.body.dataset.clinicOp==='journal');await tabs.nth(2).click();await a.goBack();await a.waitForFunction(()=>document.body.dataset.clinicOp==='journal');
 await a.goForward();await a.waitForFunction(()=>document.body.dataset.clinicOp==='signals');
 const signal=a.locator('.operator-significant-jump');await signal.focus();
 rows.push({sequence:162,kind:'input',source:'button',button_id:1,action:'pressed',at:new Date(first+162000).toISOString()});
 await a.waitForFunction(()=>document.querySelectorAll('#operator-journal-feed>li').length===162);
 assert.equal(await signal.evaluate(e=>document.activeElement===e),true,'poll stole keyboard focus');
 const p=await c.newPage();await p.goto(origin+'/console#params');await p.waitForFunction(()=>document.body.dataset.clinicPhone==='params');
 await a.locator('#clinic-prefs .icon-ctl').click();await a.locator('#prefs-menu button[lang="zh"]').click();
 await p.waitForFunction(()=>document.documentElement.lang==='zh');
 const dark=a.locator('#prefs-menu button').nth(1);await dark.click();
 await p.waitForFunction(()=>document.documentElement.dataset.clinicTheme==='dark');
 await p.close();await tabs.nth(0).click();mode='off';
 await a.waitForFunction(()=>document.querySelector('#operator-journal-feed').dataset.journalMode==='off');
 const empty=await a.locator('.dialog-empty').textContent(),foot=await a.locator('.dialog-dock>span').textContent();assert(empty.includes(foot),'disabled journal is not an empty active visit');
 const access=a.locator('.clinic-panes button');const before=journalReads;await a.goto(origin+'/console/operator?viewer=1#journal');
 await a.waitForFunction(()=>document.body.dataset.clinicOp==='diagnostics');assert.equal(await access.count(),1);assert.equal(await a.locator('.conversation').count(),0);
 await a.waitForTimeout(1250);assert.equal(before,journalReads,'status-only role requested the private journal');
 assert.deepEqual(errors,[]);console.log('PASS: role isolation, navigation, focus stability, cross-window preferences, off state and bounded health ticks');
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
