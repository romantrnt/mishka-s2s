/* Run on an authorized local V12 build with playwright-core + Chromium installed.
 * No server: every browser request is intercepted, all records and edits are synthetic. */
'use strict';
const assert=require('node:assert/strict'), fs=require('node:fs/promises'), path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const root=path.resolve(process.env.CLINIC_UI_ROOT||path.join(__dirname,'../app/foundation/console')), origin='http://clinic.invalid';
const initial=Date.UTC(2026,0,1); let visit='fixture-A', patches=0;
let mode='bear_dialogue',monitorHandset='down',pickupHint;
let manual={online:false,writable:false,speech:false,channels:null,handset:'unknown'};
const events=[
  {kind:'lifecycle',state:'started'},
  {kind:'output',source:'tts',text:'ordinary fixture',state:'completed'},
  {kind:'input',source:'voice',text:'fixture signal',recognized:true},
  {kind:'decision',action:'SpeechReceived',reason:'help_requested',accepted:true,to_mode:'safety_stop'},
].map((e,i)=>({...e,sequence:i+1,at:new Date(initial+i*1000).toISOString()}));
const screenshotDir=process.env.SYNTHETIC_SCREENSHOTS;
const settings={csrf_token:'fixture',revision:'r',schema_version:1,parameters:[
  {key:'volume',type:'int',label:'Громкость',group:'audio',value:1,default:1,min:0,max:10},
  {key:'led',type:'int',label:'Подсветка',group:'lighting',value:1,default:1,min:0,max:10},
  {key:'speed',type:'enum',label:'Темп',group:'audio',value:'slow',default:'slow',options:[{value:'slow',label:'Медленно'},{value:'fast',label:'Быстро'}],applied_value:'slow'},
  {key:'unsupported',type:'int',label:'Недоступная настройка',group:'audio',value:2,default:2,apply_mode:'next_playback',supported:false,reason:'Нет поддержки.'}]};
const types={'.html':'text/html','.js':'application/javascript','.css':'text/css','.json':'application/json','.webp':'image/webp','.svg':'image/svg+xml','.woff2':'font/woff2'};
async function run(){
  await fs.access(path.join(root,'clinic.js')); // Build from the same source revision first.
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_BIN||undefined,args:['--disable-dev-shm-usage','--disable-background-networking']});
  try {
    const ctx=await browser.newContext({serviceWorkers:'block'}), pg=await ctx.newPage();
    await ctx.route('**/*',async r=>{
      const u=new URL(r.request().url()),p=u.pathname;
      if(u.origin!==origin) return r.abort();
      if(p==='/stand/operator/session-journal')return r.fulfill({json:{mode:'session',visit_id:visit,events}});
      if(p==='/stand/operator')return r.fulfill({json:{cursor:0,stream:'fixture',items:[],alert:null,mode,health:{runtime:'READY',status:'ok',hardware_mode:'physical',phone_connected:true,handset:monitorHandset,hid:'active',audio:'ready',lighting:'available',lit_channels:0,...(pickupHint?{pickup_hint:pickupHint}:{})},sampled_at:Date.now()/1000}});
      if(p==='/stand/operator/settings'){
        if(r.request().method()==='PATCH'){
          patches++;return r.fulfill({status:422,json:{error:{message:'Значение не принято.',fields:{volume:'Ошибка проверки на сервере.'}}}});
        }return r.fulfill({json:settings});
      }
      if(p==='/stand/operator/manual')return r.fulfill({json:manual});
      if(p==='/console'||p.startsWith('/console/')){
        const name=p==='/console'?'index.html':p==='/console/operator'?'operator.html':p.slice(9);
        if(!name.split('/').includes('..')){
          try{return r.fulfill({contentType:types[path.extname(name)]||'application/octet-stream',body:await fs.readFile(path.join(root,name))})}catch{}
        }
      }
      return r.fulfill({status:404,body:''});
    });
    const pane=i=>pg.locator('.clinic-panes button').nth(i).click();
    await pg.goto(origin+'/console/operator');
    await pg.locator('.turn.bear').first().waitFor();
    await pane(1);
    const jq=pg.locator('#journal-find'),js=pg.locator('#journal-find-status');
    const filter=s=>pg.locator('[data-journal-filter="'+s+'"]').click(), visible=()=>pg.locator('#operator-journal-feed > li:visible').count();
    await filter('speech');await jq.fill('Сеанс начат');
    await pg.waitForFunction(()=>document.querySelector('#journal-find-status').textContent==='Ничего не найдено');
    assert.equal(await visible(),0,'search counts only the active category');
    await filter('all');
    await pg.waitForFunction(()=>document.querySelector('#journal-find-status').textContent==='Найдено: 1');
    assert.equal(await visible(),1,'category change refreshes an existing search');
    await filter('events');await pane(2);
    await pg.locator('.operator-significant-jump').first().click();
    const target=pg.locator('#operator-journal-feed li[data-significant="true"]');
    assert.equal(await jq.inputValue(),'','a signal jump clears an obstructing search');
    assert(await target.isVisible(),'signal target is visible, not just scrolled');
    assert(await target.evaluate(e=>document.activeElement===e),'keyboard follows jump');
    assert.equal(await pg.locator('[data-journal-filter=all]').getAttribute('aria-pressed'),'true');
    await filter('speech');await jq.fill('fixture signal');await pane(2);
    await pg.locator('.operator-significant-jump').first().click();
    assert.equal(await jq.inputValue(),'fixture signal','compatible search is preserved');
    assert.equal(await pg.locator('[data-journal-filter=speech]').getAttribute('aria-pressed'),'true');
    visit='fixture-B';await pg.locator('#operator-refresh').click();
    await pg.waitForFunction(()=>document.querySelector('#operator-journal-feed')._clinicVisit==='fixture-B'&&!document.querySelector('#journal-find').value);
    assert.equal(await js.textContent(),'','old visitor search does not carry into the next visit');
    await pg.goto(origin+'/console');await pane(1);
    const sq=pg.locator('#settings-find'),save=pg.locator('#operator-settings-save'),
      vol=pg.locator('#operator-setting-0'), led=pg.locator('#operator-setting-1'),
      groups=pg.locator('.setting-groups button'), err=pg.locator('#operator-setting-0-error');
    async function checkError(message){
      await vol.waitFor();
      await pg.waitForFunction(()=>document.activeElement?.id==='operator-setting-0');
      assert(await err.isVisible(),'field-specific error visible');
      assert.match(await err.textContent(),message);
      assert.equal(await vol.getAttribute('aria-invalid'),'true');
    }
    await vol.fill('99');await groups.last().click();
    assert(!await vol.isVisible());await save.click();
    await checkError(/Максимум/);assert.equal(await vol.inputValue(),'99');assert.equal(patches,0);
    // Keep filters that already include the invalid control.
    await groups.nth(1).click();await save.click();await checkError(/Максимум/);
    assert.equal(await groups.nth(1).getAttribute('aria-pressed'),'true');
    await sq.fill('Подсветка');await led.waitFor();assert(!await vol.isVisible());
    await save.click();await checkError(/Максимум/);assert.equal(await sq.inputValue(),'');
    await vol.fill('5');await groups.last().click();await save.click();
    await checkError(/Ошибка проверки на сервере/);assert.equal(await vol.inputValue(),'5');assert.equal(patches,1);
    assert.equal(await groups.first().getAttribute('aria-pressed'),'true');
    const info=pg.locator('#clinic-inspector'), reading=(label)=>info.locator('dt').filter({hasText:label}).locator('..').locator('dd');
    assert.equal(await reading('Черновик').textContent(),'5');
    assert.equal(await reading('Задано на сервере').textContent(),'1');
    await vol.fill('6');await pg.waitForFunction(()=>document.querySelector('#clinic-inspector').textContent.includes('Черновик6'));
    await pg.locator('#operator-setting-2').selectOption('fast');
    assert.equal(await reading('Черновик').textContent(),'Быстро');assert.equal(await reading('Задано на сервере').textContent(),'Медленно');
    assert.equal(await reading('На телефоне').textContent(),'Медленно');
    await pg.locator('[data-clinic-key=unsupported]').focus();
    await pg.waitForFunction(()=>document.querySelector('#clinic-inspector h2')?.textContent==='Недоступная настройка');
    assert.equal(await info.locator('dt').filter({hasText:'Применяется'}).count(),0,'unsupported field has no misleading future-application promise');
    await pg.locator('#operator-setting-2').focus();
    if(screenshotDir){await fs.mkdir(screenshotDir,{recursive:true});await pg.screenshot({path:path.join(screenshotDir,'parameters-enum.png'),animations:'disabled'})}
    // Independent device/manual streams can have different freshness. Hold only the synthetic
    // device frame while injecting realistic operator snapshots; never send a command.
    await pane(0);
    const frame=async(handset,lights)=>pg.evaluate(([handset,lights])=>{
      const stage=document.querySelector('#phone-stage');
      Object.defineProperty(stage,'_clinicFrame',{configurable:true,get:()=>({handset,lights,silentMode:false}),set(){}});
      stage.dispatchEvent(new Event('clinic-device'));
    },[handset,lights]);
    const tally=pg.locator('.device-lighting strong');
    await frame('down',{});await pg.waitForFunction(()=>document.querySelector('.station-plate')?.dataset.pose==='down');
    assert.equal(await tally.textContent(),'—');assert.equal(await pg.locator('.channel-strip i[data-state=unknown]').count(),18);
    await frame('up',{14:1});await pg.waitForFunction(()=>document.querySelector('.channel-strip i[data-on=true]'));
    assert.equal(await tally.textContent(),'—');assert.equal(await pg.locator('.channel-strip i[data-state=unknown]').count(),17);
    await frame('unknown',null);
    manual={online:true,manual:true,writable:false,handset:'up',channels:Array.from({length:18},(_,i)=>Number(i===14)),visit:'fixture-C',revision:'r'};
    await pg.evaluate(()=>window.dispatchEvent(new Event('review-update')));
    await pg.waitForFunction(()=>document.querySelector('.station-plate')?.dataset.pose==='up');
    assert.equal(await tally.textContent(),'1 / 18');assert.equal(await pg.locator('.fixed-device figcaption').count(),0,'no stale warning on the chosen fresh stream');
    manual={...manual,handset:'unknown'};await frame('up',Array(18).fill(0));
    await pg.evaluate(()=>window.dispatchEvent(new Event('review-update')));
    await pg.locator('.fixed-device figcaption').waitFor();
    assert.equal(await pg.locator('.station-plate').getAttribute('data-pose'),'unknown');
    manual={...manual,writable:true,channels:[0,1]};await pane(2);
    await pg.evaluate(()=>window.dispatchEvent(new Event('review-update')));
    await pg.waitForFunction(()=>document.querySelector('.manual-desk .key-map')?.dataset.coverage==='partial');
    const line=pg.locator('.manual-grid [data-channel="2"]');
    assert(await line.isDisabled(),'missing channel cannot toggle');assert.equal(await line.getAttribute('aria-pressed'),null);
    assert.equal(await line.locator('small').textContent(),'—');assert.equal(await pg.locator('.manual-tally b').textContent(),'—');
    await pg.goto(origin+'/console/operator');const diagram=pg.locator('.instrument-plate .key-map');
    await pg.waitForFunction(()=>document.querySelector('.instrument-plate .key-map')?.dataset.coverage==='partial');
    assert.match(await diagram.getAttribute('aria-label'),/неполные/);
    const strokes=await diagram.locator('.key-art-cap[data-state=unknown]').first().evaluate(e=>getComputedStyle(e).strokeDasharray);
    manual={...manual,channels:Array(18).fill(0)};await pg.evaluate(()=>window.dispatchEvent(new Event('review-update')));
    await pg.waitForFunction(()=>document.querySelector('.instrument-plate .key-map')?.dataset.coverage==='complete');
    assert.notEqual(strokes,await diagram.locator('.key-art-cap[data-state=off]').first().evaluate(e=>getComputedStyle(e).strokeDasharray));
    const meter=l=>pg.locator('.instrument-readings dt').filter({hasText:l}).locator('..').locator('dd');
    manual={...manual,handset:'up',channels:Array.from({length:18},(_,i)=>Number(i===4))};
    await pg.evaluate(()=>window.dispatchEvent(new Event('review-update')));
    await pg.waitForFunction(()=>document.querySelector('.instrument-plate [data-channel="4"]')?.dataset.state==='on');
    assert.equal(await meter('Задано каналов').textContent(),'1 из 18','aggregate 0 cannot contradict one illuminated channel on this diagram');
    assert.equal(await meter('Трубка').textContent(),'Положена','position agrees with the fresh page-level handset status');
    assert.equal(await diagram.getAttribute('data-handset'),'down','diagram and page status share the same position');
    assert.match(await pg.locator('#operator-handset-state').textContent(),/положена/i);
    manual={...manual,channels:[1]};await pg.evaluate(()=>window.dispatchEvent(new Event('review-update')));
    await pg.waitForFunction(()=>document.querySelector('.instrument-plate .key-map')?.dataset.coverage==='partial');
    assert.equal(await meter('Задано каналов').textContent(),'—','partial diagram cannot claim old aggregate total');
    // A logical manual pose must not erase the physical reseat/lift instruction.
    mode='idle';pickupHint='reseat_handset';
    for(const [label,hint] of [['Проверьте контакт',pickupHint],['Ожидание снятия',undefined]]){
      pickupHint=hint;await pg.locator('#operator-refresh').click();
      await pg.waitForFunction(label=>[...document.querySelectorAll('.instrument-readings dt')].find(e=>e.textContent==='Трубка')?.nextElementSibling?.textContent===label,label);
      assert.equal(await diagram.getAttribute('data-handset'),'down');
      assert.match(await pg.locator('#operator-handset-state').textContent(),/положите трубку|положите её/i);
    }
    monitorHandset='unknown';mode='bear_dialogue';await pg.locator('#operator-refresh').click();
    await pg.waitForFunction(()=>document.querySelector('.instrument-plate .key-map')?.dataset.handset==='up');
    assert.equal(await meter('Трубка').textContent(),'Поднята','fresh manual status is a fallback when the health sample has no position');
    if(screenshotDir)await pg.screenshot({path:path.join(screenshotDir,'dialog-synthetic.png'),animations:'disabled'});
    console.log('PASS: journal category+query counts, live recount, signal source focus, compatible filters, visit isolation; local and HTTP 422 field reveal, keyboard focus, draft preservation.');
  }finally{await browser.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});
