// Run with the normal web/clinic build deps and playwright-core + Chromium.
// Optional: PLAYWRIGHT_MODULE=/path/to/playwright-core CHROMIUM_PATH=/path/to/chromium.
// No stand, credentials, private CAD files, physical devices or network required.
const assert=require('node:assert/strict');
const path=require('node:path');
const {createRequire}=require('node:module');
const ui=path.resolve(__dirname,'../web/clinic');
const webRequire=createRequire(path.join(ui,'package.json'));
const {build}=webRequire('esbuild');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');

async function appBundle(){
 const cap='M0,0 L20,0 L20,20 L0,20 Z';
 const paths=Object.fromEntries(['bed','receiver',...Array.from({length:7},(_,i)=>'key'+(i+1))].map(k=>[k,cap]));
 const keys=Object.fromEntries(Array.from({length:7},(_,i)=>[i+1,{bbox:[0,0,20,20],digit:cap,color:'#999'}]));
 const result=await build({stdin:{resolveDir:ui,loader:'jsx',contents:`import React from 'react';import {createRoot} from 'react-dom/client';import {ManualDesk} from './src/ManualDesk.jsx';createRoot(document.querySelector('main')).render(<ManualDesk/>);`}, bundle:true,write:false,define:{'process.env.NODE_ENV':'"production"'},plugins:[{name:'synthetic-cad',setup(b){
  b.onResolve({filter:/(cad-outline|key-artwork|brand-paths)\.json$/},a=>({path:a.path,namespace:'synthetic-cad'}));
  b.onLoad({filter:/.*/,namespace:'synthetic-cad'},a=>({loader:'json',contents:JSON.stringify(a.path.endsWith('cad-outline.json')?{paths}:a.path.endsWith("key-artwork.json")?{keys}:{archi:[],clinic:[]})}));
 }}]});
 return result.outputFiles[0].text;
}

(async()=>{
 const js=await appBundle(),browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||undefined,headless:true});
 try {
  const page=await browser.newPage({serviceWorkers:'block'}),origin=(process.env.MANUAL_TEST_HTTP==='1'?'http':'https')+'://draft-test.invalid',api='/stand/operator/manual';
  let visit='visit-1',up=true,getStatus=200,postStatus=200,offline=false,posts=[],waitGet=null,startGet=null;
  page.setDefaultTimeout(5000);
  const snap=()=>({online:true,writable:true,speech:up,handset:up?'up':'down',visit,revision:'2',csrf:'fixture',channels:Array(18).fill(0)});
  // Drive the real review-update poll deterministically, without periodic overlap.
  await page.addInitScript(()=>{const set=window.setInterval;window.setInterval=(cb,ms,...a)=>ms===1200?0:set(cb,ms,...a)});
  await page.route('**/*',async r=>{
   const url=new URL(r.request().url());assert.equal(url.origin,origin);
   if(url.pathname==='/')return r.fulfill({contentType:'text/html',body:'<main></main><script src="/ui.js"></script>'});
   if(url.pathname==='/ui.js')return r.fulfill({contentType:'application/javascript',body:js});
   if(url.pathname!==api)return r.fulfill({status:404,body:''});
   if(r.request().method()==='POST'){
    posts.push(r.request().postDataJSON());
    return r.fulfill({status:postStatus,json:postStatus===200?snap():{error:'forbidden'}});
   }
   if(waitGet){const wait=waitGet;startGet?.();await wait}
   if(offline)return r.abort('failed');
   return r.fulfill({status:getStatus,json:getStatus===200?snap():{}});
  });
  const box=page.locator('.operator-input textarea'),send=page.locator('.operator-input button');
  const settled=()=>page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  const poll=async()=>{
   const done=offline?page.waitForEvent('requestfailed',{predicate:r=>r.url().endsWith(api)}):page.waitForResponse(r=>r.url().endsWith(api)&&r.request().method()==='GET');
   await page.evaluate(()=>window.dispatchEvent(new Event('review-update')));
   const response=await done;if(!offline)await response.finished();await settled();
  };
  const expected=async(text,disabled)=>{
   assert.equal(await box.inputValue(),text);assert.equal(await box.isDisabled(),disabled);
   assert.equal(await send.isDisabled(),disabled||!text.trim());
  };
  const post=async()=>{
   const reloaded=page.waitForResponse(r=>r.url().endsWith(api)&&r.request().method()==='GET');
   await send.click();await (await reloaded).finished();await settled();
  };
  await page.goto(origin);await box.fill('first fixture');await expected('first fixture',false);
  for(const kind of ['503','offline']){
   getStatus=kind==='503'?503:200;offline=kind==='offline';await poll();
   assert.equal(await send.isDisabled(),true);assert.equal(await box.isDisabled(),true);
   assert.equal(posts.length,0);
   getStatus=200;offline=false;await poll();await expected('first fixture',false);
  }
  getStatus=503;await poll();visit='visit-2';getStatus=200;await poll();await expected('',false);
  visit='visit-1';await poll();await expected('',false); // old content was forgotten, not just hidden
  await box.fill('another fixture');up=false;await poll();await expected('',true);
  up=true;await poll();await expected('',false);
  for(const status of [401,403]){
   await box.fill('private fixture');getStatus=status;await poll();await expected('',true);
   getStatus=200;await poll();await expected('',false);
  }
  for(const reason of ['visibility','page-cache']){
   await box.fill('before background');const previousCount=posts.length;
   let release,started;const began=new Promise(r=>started=r);startGet=started;waitGet=new Promise(r=>release=r);
   await page.evaluate(reason=>{
    if(reason==='visibility'){Object.defineProperty(document,'hidden',{value:true,configurable:true});document.dispatchEvent(new Event('visibilitychange'))}
    else window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
   },reason);
   await settled();await expected('',true);
   await page.evaluate(reason=>{
    if(reason==='visibility'){Object.defineProperty(document,'hidden',{value:false,configurable:true});document.dispatchEvent(new Event('visibilitychange'))}
    else window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));
   },reason);
   await began;await settled();await expected('',true);
   await page.locator('.manual-speech').evaluate(form=>form.requestSubmit());await settled();
   assert.equal(posts.length,previousCount);
   const confirmed=page.waitForResponse(r=>r.url().endsWith(api));
   waitGet=null;startGet=null;release();await (await confirmed).finished();await settled();
   await expected('before background',false);
  }
  if(process.env.MANUAL_TEST_HTTP==='1')assert.deepEqual(await page.evaluate(()=>[isSecureContext,typeof crypto.randomUUID]),[false,'undefined']);
  await box.fill('not authorized');postStatus=403;await post();await expected('',false);
  assert.equal(posts.length,1);
  await box.fill('explicit command');postStatus=200;await post();await expected('',false);
  assert.equal(posts.length,2);assert.equal(posts.at(-1).visit,'visit-1');assert.equal(posts.at(-1).text,'explicit command');
  const uuidV4=/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  assert.ok(posts.every(cmd=>uuidV4.test(cmd.request_id)));assert.notEqual(posts[0].request_id,posts[1].request_id);
  await page.evaluate(()=>{Object.defineProperty(crypto,'randomUUID',{value:undefined});Object.defineProperty(crypto,'getRandomValues',{value:undefined})});
  await box.fill('cannot send');await send.click();await settled();
  assert.equal(posts.length,2);assert.equal(await page.locator('.manual-speech .manual-error').textContent(),'Команда не принята');
  await box.fill('not persisted');await page.reload();await box.waitFor();await settled();await expected('',false);
  console.log('PASS: visit-bound drafts, hidden/visible, restored page, auth loss, explicit sends and UUIDv4; no device traffic.');
 } finally {await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
