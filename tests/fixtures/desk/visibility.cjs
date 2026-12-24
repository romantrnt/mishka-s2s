// Actual Chromium page/script lifecycle, with synthetic feed/geometry and only document.hidden overridden.
// Optional explicit pre-fix desk.js proves the hidden-at-start regression without any stand access.
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const fs=require('node:fs'),path=require('node:path'),cp=require('node:child_process');
const files=path.resolve(__dirname,'../../../scripts/desk_web');
const data=JSON.parse(cp.execFileSync(process.env.PYTHON||'python3',[path.join(__dirname,'atlas_feed.py')],{maxBuffer:2e6}))[64];
const synPath='M0,0 L10,0 L10,10 L0,10 Z';
const geometry={schema:1,paths:{bed:synPath,receiver:synPath,...Object.fromEntries(Array.from({length:7},(_,i)=>['key'+(i+1),'M'+(i*12)+',0 L'+(i*12+10)+',0 L'+(i*12+10)+',10 L'+(i*12)+',10 Z']))},keys:Object.fromEntries(Array.from({length:7},(_,i)=>[String(i+1),{color:'#123456',bbox:[0,0,10,10],digit:synPath,emblem:i>=5?synPath:null}]))};
const types={'index.html':'text/html','desk.css':'text/css','desk.js':'application/javascript','topology.js':'application/javascript','device.js':'application/javascript','service-view.js':'application/javascript'};
const origin='http://127.0.0.1:19377';
async function scenario(browser,{hidden,baseline}) {
  const page=await browser.newPage({viewport:{width:1540,height:930},deviceScaleFactor:1});
  const errors=[],snapshots=[];let geometryGets=0;
  page.on('pageerror',e=>errors.push(e.message));
  try {
    await page.addInitScript(hidden=>{
      let value=hidden;
      Object.defineProperty(document,'hidden',{configurable:true,get:()=>value});
      window.__simulateDeskVisibility=next=>{value=next;document.dispatchEvent(new Event('visibilitychange'))};
    },hidden);
    await page.route(origin+'/**',async route=>{
      const p=new URL(route.request().url()).pathname.slice(1)||'index.html';
      if(p==='device-geometry'){geometryGets++;return route.fulfill({json:geometry});}
      if(p==='snapshot'){
        const h=route.request().headers();snapshots.push([h['x-desk-client-phase']||null,h['x-desk-client-visibility']||null]);
        return route.fulfill({json:data});
      }
      if(!Object.hasOwn(types,p))return route.fulfill({status:404,body:''});
      return route.fulfill({body:fs.readFileSync(p==='desk.js'&&baseline?baseline:path.join(files,p)),contentType:types[p]});
    });
    await page.goto(origin+'/');
    await page.waitForFunction(()=>document.querySelectorAll('#deviceArt .key-art').length===7);
    await page.waitForTimeout(2200);
    const initial=snapshots.slice();
    assert.equal(geometryGets,1);
    if(hidden){
      assert.deepEqual(initial,baseline?[]:[['bootstrap','hidden']]);
      await page.evaluate(()=>window.__simulateDeskVisibility(false));
      await page.waitForFunction(()=>document.querySelector('#state').textContent==='Fixture feed');
      const visibleUntil=Date.now()+3200;while(snapshots.length<initial.length+2&&Date.now()<visibleUntil)await page.waitForTimeout(100);
      assert(snapshots.length>=initial.length+2,'visible transition did not resume polling');
      if(!baseline)assert(snapshots.slice(initial.length).every(x=>x[0]==='follow'&&x[1]==='visible'));
    }else{
      assert(initial.length>=3,'visible startup did not follow');
      if(!baseline){assert.deepEqual(initial[0],['bootstrap','visible']);assert(initial.slice(1).every(x=>x[0]==='follow'&&x[1]==='visible'));}
    }
    await page.waitForFunction(()=>!polling);
    await page.evaluate(()=>window.__simulateDeskVisibility(true));
    const beforeHide=snapshots.length;
    await page.waitForTimeout(baseline?1800:5300);
    if(baseline)assert.equal(snapshots.length,beforeHide,'baseline hidden interval must remain parked');
    else{assert(snapshots.length>=beforeHide+1&&snapshots.length<=beforeHide+3,'hidden follow must be slower, not stopped');assert(snapshots.slice(beforeHide).every(x=>x[0]==='follow'&&x[1]==='hidden'))}
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({version:baseline?'baseline':'candidate',initial_document:hidden?'hidden':'visible',geometry_gets:geometryGets,snapshot_initial:initial,snapshot_after_visible:beforeHide,snapshot_after_rehide:snapshots.length,page_errors:errors}));
  }finally{await page.close();}
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM||undefined,args:['--no-sandbox','--disable-dev-shm-usage']});
  try{
    console.log('Chromium '+browser.version());
    if(process.env.MISHKA_VISIBILITY_BASELINE){
      await scenario(browser,{hidden:true,baseline:process.env.MISHKA_VISIBILITY_BASELINE});
      await scenario(browser,{hidden:false,baseline:process.env.MISHKA_VISIBILITY_BASELINE});
    }
    await scenario(browser,{hidden:true});await scenario(browser,{hidden:false});
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exit(1)});
