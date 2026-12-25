// Actual Chromium -> authenticated broker -> actual local synthetic SSE upstream.
// No phone, microphone, raw dialogue or live stand access.
const assert=require('node:assert/strict'),cp=require('node:child_process'),rl=require('node:readline'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
(async()=>{
 const child=cp.spawn(process.env.PYTHON||'python3',[path.join(__dirname,'realtime_harness.py')],{stdio:['pipe','pipe','inherit']});
 const lines=rl.createInterface({input:child.stdout})[Symbol.asyncIterator]();
 const next=async()=>JSON.parse((await lines.next()).value);let browser;
 try{
  const {port,ticket}=await next(),origin='http://127.0.0.1:'+port;
  browser=await chromium.launch({executablePath:process.env.CHROMIUM||undefined,args:['--no-sandbox','--disable-dev-shm-usage']});
  const context=await browser.newContext({viewport:{width:1366,height:768}}),pg=await context.newPage(),errors=[];pg.on('pageerror',e=>errors.push(e.message));
  const auth=await context.request.post(origin+'/unlock',{headers:{Origin:'null','Content-Type':'application/x-www-form-urlencoded'},data:'ticket='+encodeURIComponent(ticket)});assert.equal(auth.status(),200);
  await pg.goto(origin+'/');await pg.waitForFunction(()=>isFastLive()&&document.querySelectorAll('#deviceArt .key-art').length===7);
  await pg.evaluate(()=>{window.__edges=[];let el=document.querySelector('#hdrHook'),prev=el.textContent;new MutationObserver(()=>{if(el.textContent!==prev){prev=el.textContent;window.__edges.push([prev,Date.now()])}}).observe(el,{childList:true,subtree:true,characterData:true})});
  const cmd=async command=>{child.stdin.write(command+'\n');return next()};
  const times=[];
  for(let i=0;i<8;i++){
   const command=i%2?'down':'up',target=command==='up'?'HANDSET ↑':'HANDSET ↓',event=await cmd(command);
   await pg.waitForFunction(expected=>window.__edges.some(e=>e[0]===expected),target);
   await pg.waitForFunction(expected=>document.querySelector('#hdrHook').textContent===expected,target);
   const painted=await pg.evaluate(expected=>window.__edges.findLast(e=>e[0]===expected)[1],target);
   times.push(Math.max(0,painted-event.event_ms));
   assert(times.at(-1)<300,'fast render exceeded 300ms: '+times.at(-1));
   assert.equal(await pg.locator('#lamps i.lit').count(),command==='up'?2:0);
   await pg.waitForTimeout(70);
  }
  await pg.locator('#pause').click();await cmd('up');await pg.waitForTimeout(180);assert.equal(await pg.locator('#hdrHook').textContent(),'HANDSET ↓');
  await pg.locator('#pause').click();await pg.waitForFunction(()=>document.querySelector('#hdrHook').textContent==='HANDSET ↑');
  await cmd('drop');await pg.waitForFunction(()=>!isFastLive(),null,{timeout:3500});
  await cmd('resume');await pg.waitForFunction(()=>isFastLive()&&document.querySelector('#hdrHook').textContent==='HANDSET ↑',null,{timeout:5000});
  // Archive and realtime are independent; header must report each actual lane.
  await cmd('archive-drop');await pg.waitForFunction(()=>document.querySelector('#state').textContent==='Archive unavailable'&&document.querySelector('#fastState').dataset.live==='true');
  assert.equal(await pg.locator('#onlineDot').evaluate(e=>e.classList.contains('on')),true);
  await cmd('drop');await pg.waitForFunction(()=>document.querySelector('#state').textContent==='Feed offline'&&document.querySelector('#fastState').textContent==='Unavailable');
  assert.equal(await pg.locator('#onlineDot').evaluate(e=>e.classList.contains('on')),false);
  await cmd('archive-resume');await pg.waitForFunction(()=>document.querySelector('#state').textContent==='Feed live'&&document.querySelector('#fastState').textContent==='Slow fallback');
  await cmd('resume');await pg.waitForFunction(()=>isFastLive());
  assert.deepEqual(errors,[]);
  const sorted=times.slice().sort((a,b)=>a-b);
  console.log(JSON.stringify({samples:times.map(x=>Math.round(x)),p50_ms:Math.round((sorted[3]+sorted[4])/2),max_ms:Math.round(sorted.at(-1)),hold:'pass',disconnect:'pass',reconnect:'pass',page_errors:errors}));
 }finally{if(browser)await browser.close();child.stdin.write('quit\n');child.stdin.end();await new Promise(r=>child.once('exit',r))}
})().catch(err=>{console.error(err);process.exit(1)});
