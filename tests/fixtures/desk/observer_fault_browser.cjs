// Actual Chromium full atlas; synthetic producer data and deterministic age fault transitions.
// No external network, credentials, real devices, or production stand.
const assert=require('node:assert/strict'),fs=require('fs'),path=require('path'),cp=require('child_process');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const files=path.resolve(__dirname,'../../../scripts/desk_web'),baseline=process.env.DESK_BASELINE_WEB,output=process.env.QA_OUTPUT||'/output';
const cases=JSON.parse(cp.execFileSync(process.env.PYTHON||'python3',[path.join(__dirname,'observer_fault_feed.py')],{maxBuffer:2e6}));
const p='M0,0 L10,0 L10,10 Z',geometry={schema:1,paths:{bed:p,receiver:p,...Object.fromEntries(Array.from({length:7},(_,i)=>['key'+(i+1),'M'+(i*12)+',0 L'+(i*12+10)+',0 L'+(i*12+10)+',10 Z']))},keys:Object.fromEntries(Array.from({length:7},(_,i)=>[String(i+1),{color:'#123456',bbox:[0,0,10,10],digit:p,emblem:i>=5?p:null}]))};
const types={'index.html':'text/html','desk.css':'text/css','desk.js':'application/javascript','topology.js':'application/javascript','device.js':'application/javascript','service-view.js':'application/javascript'};
const origin='http://127.0.0.1:19380';
const layouts=async pg=>pg.evaluate(()=>{const failures=[];for(const e of document.querySelectorAll('.device #usb .row,.device #usbRecovery .row')){
 const r=e.getBoundingClientRect(),parent=e.closest('.device').getBoundingClientRect(),value=e.querySelector('span:last-child');
 if(r.bottom>parent.bottom+1||r.top<parent.top-1)failures.push(e.textContent+' outside device');
 if(value.scrollWidth>value.clientWidth+1&&value.classList.contains('role-attention'))failures.push(e.textContent+' attention clipped');
}
 for(const [container,selector] of [['#spans','.ts-head,.ts-row'],['#llmMeta','.qitem']]){
  const area=document.querySelector(container),bounds=area.getBoundingClientRect();
  for(const row of area.querySelectorAll(selector)){const r=row.getBoundingClientRect();if(r.top<bounds.top-1||r.bottom>bounds.bottom+1)failures.push(container+' row clipped: '+row.textContent);
   for(const e of row.querySelectorAll('b,span:not(:first-child)')){const range=document.createRange();range.selectNodeContents(e);const glyph=range.getBoundingClientRect();if(glyph.top<r.top-1||glyph.bottom>r.bottom+1||glyph.right>bounds.right+1)failures.push(container+' numeric glyph clipped: '+e.textContent)}
  }
 }
 const identity=document.querySelector('#identityFacts');if(identity&&identity.scrollWidth>identity.clientWidth+1)failures.push('Identity facts clipped');
 return failures});
(async()=>{
 const b=await chromium.launch({executablePath:process.env.CHROMIUM||undefined,args:['--no-sandbox','--disable-dev-shm-usage']});let mode='healthy',frozen=null,seq=0,counter=123;
 const errors=[];
 function snapshot(which=mode,visual=false){
  if(which==='offline')return {data:null,seq:++seq,now:Date.now()/1000,error:'endpoint unavailable'};
  if(which==='frozen'&&frozen)return frozen;
  const data=structuredClone(cases[which==='older'?'fault':Object.hasOwn(cases,which)?which:'healthy']);
  data.fixture=visual;data.now=Date.now()/1000;data.seq=++seq;data.data.sampled_unix=data.now-(which==='older'?1:0);
  data.data.writer.written_batches=counter;
  if(which==='writer')data.data.writer.ready=false;
  if(which==='frozen'){
   data.data.usb.hid.age_s=11.85;data.data.usb.lighting.age_s=11.85;
   data.data.hid.read_attempt_age_s=.85;data.data.capture.heartbeat_s=1.85;frozen=data;
  }
  return data;
 }
 async function page(dir,visual=false,motion='no-preference'){
  const pg=await b.newPage({viewport:{width:1540,height:930},reducedMotion:motion,deviceScaleFactor:1});
  pg.on('pageerror',e=>errors.push(e.message));
  await pg.addInitScript(()=>{window.topologyRAFs=0;const native=window.requestAnimationFrame.bind(window);window.requestAnimationFrame=fn=>{if(new Error().stack.includes('topology.js'))window.topologyRAFs++;return native(fn)}});
  await pg.route(origin+'/**',async r=>{const name=new URL(r.request().url()).pathname.slice(1)||'index.html';
   if(name==='live')return r.fulfill({status:503,body:''});
   if(name==='snapshot')return r.fulfill({json:snapshot(visual?'fault':mode,visual)});
   if(name==='device-geometry')return r.fulfill({json:geometry});
   if(!types[name])return r.fulfill({status:404,body:''});
   return r.fulfill({body:fs.readFileSync(path.join(dir,name)),contentType:types[name]});
  });
  await pg.goto(origin+'/');await pg.waitForFunction(()=>document.querySelectorAll('#deviceArt .key-art').length===7&&document.querySelectorAll('#usb .row').length===4);
  return pg;
 }
 try{
  if(baseline){const old=await page(baseline,true);assert((await old.locator('#usb').textContent()).includes('host only'));assert((await old.locator('#usb').textContent()).includes('RFID opt'));assert.equal(await old.locator('#identityFacts').count(),0);await old.screenshot({path:path.join(output,'observer-fault-before.png')});await old.close()}
  const visual=await page(files,true);
  assert.equal(await visual.locator('#usb .role-attention').count(),3);
  assert.equal(await visual.locator('#usb [data-role=rfid]').getAttribute('data-policy'),'required');
  assert.match(await visual.locator('#usb [data-role=rfid]').textContent(),/RFID req/);
  assert.equal(await visual.locator('#identityFacts').textContent(),'ID× R× P×');
  assert.match(await visual.locator('#identityFacts').getAttribute('title'),/ID boundary production not ready.*not whole clinical/);
  assert.match(await visual.locator('#usbRecovery').textContent(),/3 req/);
  assert.equal(await visual.locator('#usb .row[data-guest="missing or unapproved"]').count(),4);
  for(const [w,h] of [[1920,1080],[1540,930],[1536,864],[1366,768],[1280,720]]){
   await visual.setViewportSize({width:w,height:h});await visual.waitForTimeout(100);
   assert.deepEqual(await layouts(visual),[],w+'x'+h);
   await visual.screenshot({path:path.join(output,'observer-fault-'+w+'x'+h+'.png'),fullPage:true});
  }
  await visual.close();
  mode='healthy';const pg=await page(files);
  const wait=fn=>pg.waitForFunction(fn,null,{timeout:8500});
  await wait(()=>document.querySelector('#hdrHook').textContent==='HANDSET ↑'&&document.querySelector('#usb [data-role=hid]').dataset.guest==='bound');
  assert.equal(await pg.locator('#devstate dd').nth(2).textContent(),'1, 2');
  assert.equal(await pg.locator('#deviceArt .art-selection').count(),2);
  // Physical guest endpoints can be ready with max_json identity absent.
  assert.equal(await pg.locator('#identityFacts').textContent(),'ID× R× P×');
  assert.equal(await pg.locator('#usb [data-role=rfid]').getAttribute('data-policy'),'required');
  mode='max_ready';await wait(()=>document.querySelector('#identityFacts').textContent==='ID✓ R✓ P×');
  mode='guest_only';await wait(()=>document.querySelector('#identityFacts').textContent==='guest only');
  assert.equal(await pg.locator('#usb [data-role=rfid]').getAttribute('data-policy'),'optional');
  mode='unknown';await wait(()=>document.querySelector('#identityFacts').textContent==='ID? R? P?');
  assert.equal(await pg.locator('#usb [data-role=rfid]').getAttribute('data-policy'),'unknown');
  assert(!(await pg.locator('#usb [data-role=rfid]').textContent()).includes('opt'));
  mode='synthetic';await wait(()=>document.querySelector('#identityFacts').textContent==='ID✓ R✓ P× SIM');
  assert.match(await pg.locator('#identityFacts').getAttribute('title'),/synthetic identity evidence/);
  mode='healthy';await wait(()=>document.querySelector('#identityFacts').textContent==='ID× R× P×');

  // Real browser key events with every dangerous focused control; handset space is inert.
  for(const selector of ['#pause','#themeMode','#full','#zoom [data-sec="60"]','#logExpand','#logFollow']){
   const state=()=>pg.evaluate(()=>[held,engineeringTheme,!!document.fullscreenElement,win,document.querySelector('.service-log').classList.contains('expanded'),document.querySelector('#logFollow').getAttribute('aria-pressed')]);
   const before=await state();await pg.locator(selector).focus();await pg.keyboard.press('Space');await pg.keyboard.type('1234567');assert.deepEqual(await state(),before,selector);assert.equal(await pg.locator(selector).evaluate(e=>e===document.activeElement),true,'handset input changed focus');
  }
  await pg.locator('#pause').focus();await pg.keyboard.press('Enter');await wait(()=>held);await pg.keyboard.press('Enter');await wait(()=>!held);
  // Fault is a genuine producer projection; historical keys cannot be current.
  mode='fault';await wait(()=>document.querySelector('#usbRecovery').textContent.includes('3 req'));
  assert.equal(await pg.locator('#deviceArt .art-history').count(),2);assert.equal(await pg.locator('#deviceArt .art-selection').count(),0);
  assert.equal(await pg.locator('#devstate dd').nth(2).textContent(),'Unknown');assert.equal(await pg.locator('#lamps i.unsent').count(),18);
  assert.equal(await pg.locator('#hdrHook').textContent(),'HANDSET —');
  assert.match(await pg.locator('#usb [data-role=hid]').getAttribute('title'),/Host attached; guest endpoint missing; required attach role; 4 observations/);
  // Late older archive must not reassert old recovery/keypress/boot after new hardware.
  mode='healthy';await wait(()=>document.querySelector('#hdrHook').textContent==='HANDSET ↑'&&!document.querySelector('#usbRecovery').textContent.includes('3 req'));
  mode='older';await wait(()=>document.querySelector('#fastState').textContent==='Awaiting current hardware');
  assert(!(await pg.locator('#usbRecovery').textContent()).includes('3 req'));assert.equal(await pg.locator('#hdrBoot').textContent(),'WSL —');
  assert.equal(await pg.locator('#identityFacts').textContent(),'ID? R? P?');
  assert.equal(await pg.locator('#usb [data-role=rfid]').getAttribute('data-policy'),'unknown');

  assert.equal(await pg.locator('#devstate dd').nth(2).textContent(),'Unknown');assert.equal(await pg.locator('#deviceArt .art-selection').count(),0);
  await pg.screenshot({path:path.join(output,'observer-awaiting-newer.png')});
  mode='healthy';await wait(()=>document.querySelector('#hdrHook').textContent==='HANDSET ↑');
  // Writer failure is not physical LED output despite guest role remaining bound.
  mode='writer';await wait(()=>document.querySelector('#writer').textContent==='Writer unavailable');
  assert.equal(await pg.locator('#usb [data-role=lighting]').getAttribute('data-guest'),'bound');
  assert.equal(await pg.locator('#deviceArt .key-art-cap[data-state=unknown]').count(),7);
  assert.equal(await pg.locator('#lamps i.unsent').count(),18);
  // A repeated source stamp remains the same observation. Sub-observations
  // expire before the archive transport timeout; no new packet is required.
  mode='frozen';frozen=null;await wait(()=>document.querySelector('#usb [data-role=hid]').dataset.guest.startsWith('stale'));
  assert.equal(await pg.locator('#state').textContent(),'Feed live');
  assert.equal(await pg.locator('#hdrHook').textContent(),'HANDSET —');
  assert.equal(await pg.locator('#devstate dd').nth(2).textContent(),'Unknown');
  assert.equal(await pg.locator('#deviceArt .art-selection').count(),0);
  assert.equal(await pg.locator('#deviceArt .key-art-cap[data-state=unknown]').count(),7);
  await pg.screenshot({path:path.join(output,'observer-aged-before-feed-timeout.png')});
  mode='healthy';await wait(()=>document.querySelector('#hdrHook').textContent==='HANDSET ↑');
  // Genuine changed observed writer count triggers temporal topology emphasis;
  // reduced-motion view keeps live state but does not schedule animation.
  const before=await pg.evaluate(()=>window.topologyRAFs);counter+=1;
  await pg.waitForFunction(x=>window.topologyRAFs>x,before,{timeout:4000});
  const reduced=await page(files,false,'reduce');counter+=1;await reduced.waitForFunction(x=>document.querySelector('#physicalIo').textContent.includes(String(x)),counter);
  await reduced.waitForTimeout(500);assert.equal(await reduced.evaluate(()=>window.topologyRAFs),0);
  await reduced.close();await pg.close();
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'observer-fault-receipt.json'),JSON.stringify({pass:true,source:'actual Chromium + real synthetic producer projection',viewports:5,roleAttention:3,noPhoneControls:6,olderArchiveMasked:true,agedBeforeTransportTimeout:true,writerUnverified:true,identityPolicyScenarios:5,staleIdentityUnknown:true,reducedMotion:true,pageErrors:errors},null,2));
  console.log('PASS actual fault/expiry/recovery, 5 layouts, phone controls, measured animation/reduced motion');
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exit(1)});
