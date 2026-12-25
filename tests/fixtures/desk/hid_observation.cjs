// Actual isolated Chromium DOM/CSS proof on synthetic observed/cached payloads.
// This uses a synthetic geometry fixture, never a private CAD asset or stand.
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'/node_modules/playwright-core');
const root=path.resolve(__dirname,'../../..'),out=process.env.QA_OUTPUT||'/output';
(async()=>{
 const browser=await chromium.launch({executablePath:'/usr/bin/chromium',headless:true,args:['--no-sandbox','--disable-gpu','--disable-dev-shm-usage','--disable-background-networking']});
 const errors=[];const page=await browser.newPage({viewport:{width:1600,height:900}});page.on('pageerror',e=>errors.push(String(e)));
 try{
  const box=(x,y)=>`M${x},${y} L${x+24},${y} L${x+24},${y+24} L${x},${y+24} Z`;
  const positions=[[-60,-30],[-35,-60],[0,-75],[35,-60],[65,-30],[-15,-10],[18,-10]];
  const geom={schema:1,paths:{bed:'M-69,-90 L100,-90 L100,25 L-69,25 Z',receiver:box(-10,-50)},keys:{}};
  positions.forEach(([x,y],i)=>{geom.paths['key'+(i+1)]=box(x,y);geom.keys[i+1]={color:'#567c9f',bbox:[0,0,10,10],digit:'M0,0 L10,0 L10,10 L0,10 Z',emblem:null}});
  const led=Array.from({length:18},(_,k)=>[8,9,10,11].includes(k)?1:0);
  const baseline={handset:'up',usb:{lighting:{bound:true,fresh:true,age_s:.1}},writer:{ready:true},led,hid:{level_status:'observed',level_source:'last_observed_hid',pressed:[1,2],cached_pressed:[1,2],reader_alive:true,read_attempt_age_s:.02,last_raw_edge:{kind:'press',control:'button',button_id:2,age_s:1}}};
  await page.setContent('<div class="right" style="width:340px;height:110px;display:block"><div class="device" style="height:105px;min-height:105px;max-height:105px;flex:none!important;display:flex"><div id="deviceArt" style="width:184px;flex:none"></div><div></div></div></div>');
  await page.addStyleTag({content:fs.readFileSync(path.join(root,'scripts/desk_web/desk.css'),'utf8')});
  await page.evaluate(({geom,baseline})=>{window.current=baseline;window.data=()=>window.current;window.fetch=async()=>({ok:true,json:async()=>geom});},{geom,baseline});
  await page.addScriptTag({content:fs.readFileSync(path.join(root,'scripts/desk_web/device.js'),'utf8')});
  await page.waitForSelector('#deviceArt svg');
  function capture(){return page.evaluate(()=>{const h=document.querySelector('.hid-observation');return {active:[...document.querySelectorAll('.art-selection')].map(e=>Number(e.closest('.key-art').dataset.key)),history:[...document.querySelectorAll('.art-history')].map(e=>Number(e.closest('.key-art').dataset.key)),ledOn:[...document.querySelectorAll('.key-art[data-fill="on"]')].map(e=>Number(e.dataset.key)),status:h.dataset.status,text:h.textContent,title:h.title,hookUnknown:document.querySelector('.cad-handset').dataset.unknown,clipped:[...h.children].some(e=>e.scrollWidth>e.clientWidth),bottom:h.getBoundingClientRect().bottom<=document.querySelector('.device').getBoundingClientRect().bottom}})}
  let a=await capture();console.log('observed geometry',JSON.stringify(a));await page.locator('#deviceArt').screenshot({path:path.join(out,'observed-debug.png')});assert.deepEqual(a.active,[1,2]);assert.equal(a.history.length,0);assert.deepEqual(a.ledOn,[3,4]);assert.equal(a.status,'observed');assert.equal(a.clipped,false);assert.equal(a.bottom,true);await page.locator('#deviceArt').screenshot({path:path.join(out,'observed.png')});
  const fault={...baseline,handset:null,hid:{...baseline.hid,level_status:'fault_cached',pressed:null,reader_alive:false,read_attempt_age_s:60,last_raw_edge:{kind:'press',control:'button',button_id:2,age_s:69}}};
  await page.evaluate(d=>window.refreshDevice(d),fault);let b=await capture();assert.deepEqual(b.active,[]);assert.deepEqual(b.history,[1,2]);assert.deepEqual(b.ledOn,[3,4]);assert.equal(b.hookUnknown,'true');assert.equal(b.status,'fault_cached');assert.match(b.text,/HID FAULT.*last 1 2.*reader dead.*read 60.0s.*last key 2 press 69.0s/);assert.equal(b.clipped,false);assert.equal(b.bottom,true);await page.locator('#deviceArt').screenshot({path:path.join(out,'fault-cached.png')});
  await page.evaluate(d=>window.refreshDevice(d),{...fault,hid:{...fault.hid,level_status:'reader_stale',reader_alive:true}});let c=await capture();assert.deepEqual(c.active,[]);assert.deepEqual(c.history,[1,2]);assert.equal(c.status,'reader_stale');assert.match(c.text,/HID STALLED/);
  await page.evaluate(d=>window.refreshDevice(d),{...baseline,hid:{...baseline.hid,pressed:[],cached_pressed:[],last_raw_edge:{kind:'release',control:'button',button_id:2,age_s:0.1}}});let d=await capture();assert.deepEqual(d.active,[]);assert.deepEqual(d.history,[]);assert.equal(d.status,'observed');assert.match(d.text,/HID obs · none/);await page.locator('#deviceArt').screenshot({path:path.join(out,'observed-release.png')});
  await page.evaluate(d=>window.refreshDevice(d),{...baseline,hid:{pressed:[1,2]}});let legacy=await capture();assert.deepEqual(legacy.active,[]);assert.deepEqual(legacy.history,[1,2]);assert.equal(legacy.status,'unavailable');
  await page.evaluate(d=>window.refreshDevice(d),{...baseline,handset:null,led:null,hid:{level_status:'unavailable',pressed:null,cached_pressed:null}});let unknown=await capture();assert.deepEqual(unknown.active,[]);assert.deepEqual(unknown.history,[]);assert.deepEqual(unknown.ledOn,[]);assert.match(unknown.text,/HID unknown · key \?/);
  assert.deepEqual(errors,[]);const receipt={pass:true,source:'exact isolated Chromium CAD fixture',states:{observed:a,fault:b,stalled:c,recovered:d,legacy,unknown},errors};fs.writeFileSync(path.join(out,'receipt.json'),JSON.stringify(receipt,null,2));console.log(JSON.stringify(receipt));
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
