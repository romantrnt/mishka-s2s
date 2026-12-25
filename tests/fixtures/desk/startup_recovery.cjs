// Real Chromium file bootstrap -> authenticated Desk -> actual Source/Feed,
// synthetic loopback only. Native Windows scope/focus tested independently.
const assert=require('node:assert/strict'),cp=require('node:child_process'),rl=require('node:readline'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
(async()=>{
 const child=cp.spawn(process.env.PYTHON||'python3',[path.join(__dirname,'startup_recovery_harness.py')],{stdio:['pipe','pipe','inherit']});
 const lines=rl.createInterface({input:child.stdout})[Symbol.asyncIterator]();const next=async()=>JSON.parse((await lines.next()).value);let browser;
 const cmd=async command=>{child.stdin.write(command+'\n');return next()};
 async function wait(fn,ms=12000){let end=Date.now()+ms;while(Date.now()<end){let v=await fn();if(v)return v;await new Promise(r=>setTimeout(r,200))}throw Error('bounded wait timed out')}
 try{
  const {port}=await next(),origin='http://127.0.0.1:'+port;
  let off=await cmd('probe');assert.equal(off.usable,false);assert.equal(off.receipt.page_gets,0);
  await cmd('foreign');await new Promise(r=>setTimeout(r,1200));assert.equal((await cmd('probe')).usable,false);
  await cmd('warming');const ready=await wait(async()=>{let p=await cmd('probe');return p.usable?p:null});assert.equal(ready.receipt.page_gets,0);assert.equal(ready.receipt.snapshot_gets,0);
  browser=await chromium.launch({executablePath:process.env.CHROMIUM||undefined,args:['--no-sandbox','--disable-dev-shm-usage']});
  const context=await browser.newContext({viewport:{width:1366,height:768}});let pg=await context.newPage();
  const bad=await cmd('bad-bootstrap');const attempts=[];pg.on('request',req=>{if(req.url().startsWith(origin))attempts.push([req.method(),new URL(req.url()).pathname])});pg.on('requestfailed',req=>{if(req.url().startsWith(origin))attempts.push(['failed',req.failure()?.errorText])});pg.on('console',msg=>{if(msg.type()==='error')attempts.push(['console',String(msg.text()).replace(/file:\/\/\/[^ ]+/g,'file:local')])});await pg.goto(bad.uri);await pg.waitForTimeout(1400);assert(attempts.some(x=>x[0]==='POST'&&x[1]==='/unlock'));assert(attempts.some(x=>x[0]==='failed'));console.log('bad-bootstrap-observed',JSON.stringify({loc:pg.url().startsWith(origin)?new URL(pg.url()).pathname:pg.url().split(':')[0],title:await pg.title(),attempts}));
  assert.equal((await cmd('receipt')).receipt.page_gets,0);assert.equal((await cmd('receipt')).receipt.snapshot_gets,0);
  // Policy tests separately prove that native recovery closes only this exact
  // owned app; here exercise actual new authentication after a failed navigation.
  await pg.close();pg=await context.newPage();const errors=[];pg.on('pageerror',e=>errors.push(e.message));
  const good=await cmd('bootstrap');await pg.goto(good.uri);await pg.waitForURL(origin+'/',{timeout:10000});
  let current=await wait(async()=>{let r=(await cmd('receipt')).receipt;return r.page_gets===1&&r.snapshot_follow_gets>=1&&r.snapshot_data_seen?r:null});
  assert(current.snapshot_client_state_seen);assert.equal(context.pages().length,1);assert.equal(errors.length,0);
  // Actual fast source is unavailable, but authenticated engineering archive
  // is usable while the model is warming/degraded. Never gate on /ready.
  assert.equal((await cmd('probe')).usable,true);
  const before=current.snapshot_follow_gets;
  await cmd('down');await wait(async()=>{let r=(await cmd('receipt')).receipt;return !r.snapshot_data_seen&&r.snapshot_follow_gets>before?r:null});
  assert.equal((await cmd('probe')).usable,false);assert.equal((await cmd('receipt')).receipt.page_gets,1);
  await cmd('warming');current=await wait(async()=>{let r=(await cmd('receipt')).receipt;return r.snapshot_data_seen&&r.snapshot_follow_gets>before?r:null});
  assert.equal(current.page_gets,1);assert.equal(context.pages().length,1);assert.equal(errors.length,0);
  if(process.env.QA_OUTPUT)await pg.screenshot({path:path.join(process.env.QA_OUTPUT,'startup-recovered.png')});
  console.log(JSON.stringify({startupGate:'authenticated own telemetry, warmup accepted; down/foreign denied; zero preflight deliveries',badNavigation:'actual expired POST, zero browser deliveries',recovered:'actual file bootstrap/follow, one page',backendLoss:'actual page persists and follows, recovered without reload',pageGets:current.page_gets,followGets:current.snapshot_follow_gets,errors:errors.length,scope:'synthetic loopback only, native focus separate'}));
 }finally{if(browser)await browser.close();child.stdin.write('quit\n');await new Promise(r=>child.once('exit',r));}
})().catch(e=>{console.error(e);process.exit(1)});
