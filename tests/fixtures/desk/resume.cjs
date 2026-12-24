// Real Chromium + deterministic local synthetic projection. No hardware/network.
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const fs=require('fs'),path=require('path'),cp=require('child_process');
const files=path.resolve(__dirname,'../../../scripts/desk_web'),origin='http://127.0.0.1:19378';
const d=JSON.parse(cp.execFileSync(process.env.PYTHON||'python3',[path.join(__dirname,'atlas_feed.py')],{maxBuffer:2e6}))[64];
const p='M0,0 L10,0 L10,10 Z',geometry={schema:1,paths:{bed:p,receiver:p,...Object.fromEntries(Array.from({length:7},(_,i)=>['key'+(i+1),p]))},keys:Object.fromEntries(Array.from({length:7},(_,i)=>[String(i+1),{color:'#123456',bbox:[0,0,10,10],digit:p,emblem:i>=5?p:null}]))};
const types={'index.html':'text/html','desk.css':'text/css','desk.js':'application/javascript','topology.js':'application/javascript','device.js':'application/javascript','service-view.js':'application/javascript'};
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROMIUM||undefined,args:['--no-sandbox','--disable-dev-shm-usage']});
 const pg=await browser.newPage({viewport:{width:1366,height:768},deviceScaleFactor:1});
 let requests=0,mode='live',seq=0,stored=null,role='present',bound=true,fresh=true,age=.1,host=true,hostStamp=1,errors=[];
 pg.on('pageerror',e=>errors.push(e.message));
 try{
  await pg.addInitScript(()=>{let hidden=false;Object.defineProperty(document,'hidden',{configurable:true,get:()=>hidden});window.hideDesk=next=>{hidden=next;document.dispatchEvent(new Event('visibilitychange'))}});
  await pg.route(origin+'/**',async route=>{
   const name=new URL(route.request().url()).pathname.slice(1)||'index.html';
   if(name==='device-geometry')return route.fulfill({json:geometry});
   if(name==='snapshot'){
    requests++;
    if(mode==='401')return route.fulfill({status:401,body:''});
    if(mode==='offline')return route.fulfill({json:{now:Date.now()/1000,data:null,host:null,error:'endpoint unavailable'}});
    if(mode!=='duplicate'||!stored)stored={...structuredClone(d),fixture:false,now:Date.now()/1000,seq:++seq,host_stamp:hostStamp,host:host?d.host:null,data:{...structuredClone(d.data),schema:1,sampled_unix:Date.now()/1000,usb:{...d.data.usb,hid:{observed:role,bound:fresh?bound:null,fresh,age_s:age}}}};
    return route.fulfill({json:stored});
   }
   if(!types[name])return route.fulfill({status:404,body:''});
   return route.fulfill({body:fs.readFileSync(path.join(files,name)),contentType:types[name]});
  });
  const waitState=s=>pg.waitForFunction(s=>document.querySelector('#state').textContent.includes(s),s,{timeout:13000});
  const waitReads=async (base,count=1,timeout=6500)=>{const end=Date.now()+timeout;while(requests<base+count&&Date.now()<end)await pg.waitForTimeout(100);assert(requests>=base+count,'no resumed snapshot requests')};
  await pg.goto(origin+'/');await waitState('Feed live');
  // Explicit hold freezes the display but must not switch off the instruments.
  await pg.locator('#pause').click();await waitState('Display held');
  let base=requests;role='missing_or_unapproved';bound=false;
  await waitReads(base,2,3500);
  assert(!((await pg.locator('#usb').textContent()).includes('missing or unapproved')),'hold changed frozen display');
  await pg.evaluate(()=>hideDesk(true));base=requests;await waitReads(base,1,6500);
  await pg.evaluate(()=>hideDesk(false));await waitState('Display held');
  await pg.locator('#pause').click();await waitState('Feed live');
  await pg.waitForFunction(()=>document.querySelector('#usb').textContent.includes('missing or unapproved'));
  role='present';bound=true;

  // A wedged Promise ignores AbortSignal. Restoring foreground must not leave
  // the single-poll guard permanently locked; late results cannot paint.
  await pg.waitForFunction(()=>!polling);
  await pg.evaluate(()=>{const original=window.fetch;let once=true;window.fetch=(url,options)=>{if(once&&String(url).includes('/snapshot')){once=false;window.__hung=true;return new Promise(resolve=>{window.__releaseOld=resolve})}return original(url,options)};poll()});
  await pg.waitForFunction(()=>window.__hung);
  base=requests;await pg.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await waitReads(base,1,3600);await waitState('Feed live');
  await pg.evaluate(()=>window.__releaseOld(new Response(JSON.stringify({seq:999,now:1,data:null,error:'WRONG LATE SNAPSHOT'}))));
  assert(!(await pg.locator('#state').textContent()).includes('WRONG'));

  // Repeated HTTP receipts of exactly the same data must not be relabelled live.
  mode='duplicate';await waitState('Feed stale');
  assert(!(await pg.locator('#usb').textContent()).includes('bound'),'stale hardware shown live');
  mode='live';await waitState('Feed live');await pg.waitForFunction(()=>document.querySelector('#usb').textContent.includes('bound'));
  fresh=false;age=20;await pg.waitForFunction(()=>document.querySelector('#usb').textContent.toLowerCase().includes('stale'));
  assert(!(await pg.locator('#usb .row').filter({hasText:'HID'}).textContent()).includes('bound'),'stale HID role shown bound');fresh=true;age=.1;
  await pg.waitForFunction(()=>document.querySelector('#usb').textContent.includes('bound'));
  // An actual disconnection is distinct from transport staleness and 401.
  mode='offline';await waitState('endpoint unavailable');
  mode='live';await waitState('Feed live');
  mode='401';await waitState('Sign-in expired');
  mode='live';await waitState('Feed live');
  host=false;await pg.waitForFunction(()=>document.querySelector('#vitals').textContent.includes('—'));host=true;
  await pg.waitForFunction(()=>hf!==null);
  assert.deepEqual(errors,[]);
  console.log('PASS hold/background, wedged fetch resume, stale sample, disconnect/auth recovery, host reconnect',requests);
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exit(1)});
