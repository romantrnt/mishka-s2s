'use strict';
const assert=require('assert'),fs=require('fs'),vm=require('vm');
const elements=new Map(),windowListeners={},requests=[];
class Element {
  constructor(tag='div'){this.tagName=tag;this.children=[];this.listeners={};this.attributes={};this.dataset={};this.textContent='';this.value='';this.checked=false;this.hidden=false;this.disabled=false;}
  set id(value){this._id=value;elements.set(value,this);}get id(){return this._id;}
  append(...nodes){this.children.push(...nodes);}replaceChildren(...nodes){this.children=nodes;}
  setAttribute(key,value){this.attributes[key]=String(value);}addEventListener(key,fn){this.listeners[key]=fn;}
  focus(){this.focused=true;}
}
const get=id=>{if(!elements.has(id)){const element=new Element();element.id=id;}return elements.get(id);};
const clone=data=>JSON.parse(JSON.stringify(data));
const base=()=>({schema_version:'1',revision:'rev-1',csrf_token:'test-csrf-only',restart:{supported:false,reason:'Нет безопасной связи с супервизором.'},parameters:[
  {key:'volume',label:'Громкость',group:'audio',type:'integer',value:100,default:100,min:20,max:100,step:5,unit:'%',supported:true,applied_value:100,status:'applied',apply_mode:'next_playback',description:'После калибровки.'},
  {key:'gain',label:'Усиление',group:'audio',type:'number',value:1,default:1,min:.1,max:20,step:.1,unit:'×',supported:true,applied_value:1,status:'applied',apply_mode:'next_capture'},
  {key:'enabled',label:'Подсказки',group:'session',type:'bool',value:true,default:true,supported:true,applied_value:true,status:'applied',apply_mode:'next_session'},
  {key:'mode',label:'Режим',group:'lighting',type:'enum',value:'calm',default:'calm',options:[{value:'calm',label:'Спокойный'},{value:'wave',label:'Волна'}],supported:true,applied_value:'calm',status:'applied',apply_mode:'next_effect'},
  {key:'pitch',label:'Высота голоса',group:'audio',type:'number',value:null,default:null,supported:false,reason:'Маршрут не поддерживает изменение высоты.',applied_value:null,status:'unsupported'},
]});
let server=base(),status=200,fields=null,hold=null;
const context=vm.createContext({document:{getElementById:get,createElement:tag=>new Element(tag)},window:{addEventListener:(key,fn)=>windowListeners[key]=fn},AbortController,Map,Set,Number,String,Object,Array,Boolean,Error,TypeError,JSON,Math,setTimeout:()=>1,clearTimeout(){},fetch:async(url,options)=>{
  requests.push({url,options});if(hold)await hold;
  const data=status===200?clone(server):{error:{code:'test_error',message:'Проверьте значение.',fields}};
  return {ok:status===200,status,json:async()=>data};
}});
vm.runInContext(fs.readFileSync('app/foundation/console/operator-settings.js','utf8'),context);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const text=e=>e.textContent+' '+e.children.map(text).join(' ');
const input=(index,value)=>{const e=get('operator-setting-'+index);if(e.type==='checkbox')e.checked=value;else e.value=String(value);e.listeners[e.type==='checkbox'||e.tagName==='select'?'change':'input']();return e;};
const submit=()=>get('operator-settings-form').listeners.submit({preventDefault(){}});
const click=id=>get(id).listeners.click();
const pendingParameters=()=>server.parameters.map(p=>p.key==='volume'?{...p,value:80,status:'pending_next_action'}:p);
(async()=>{
  await flush();
  assert.strictEqual(requests.length,1);
  assert.strictEqual(requests[0].url,'/stand/operator/settings');
  assert.strictEqual(requests[0].options.method,'GET');
  assert.strictEqual(get('operator-settings-form').hidden,false);
  assert.strictEqual(get('operator-setting-0').type,'number','JSONSchema integer type is editable');
  assert.strictEqual(get('operator-setting-1').type,'number','JSONSchema number type is editable');
  assert.strictEqual(get('operator-setting-4').disabled,true);
  assert(text(get('operator-settings-fields')).includes('Маршрут не поддерживает'));
  assert(!text(get('operator-settings-fields')).includes('test-csrf'));
  assert(!text(get('operator-settings-fields')).includes('volume'),'machine key is not displayed');
  assert(text(get('operator-settings-restart')).includes('Нет безопасной связи'));
  assert(text(get('operator-settings-fields')).includes('Применено'));
  input(0,80);
  assert.strictEqual(requests.length,1,'editing never sends a request');
  assert.strictEqual(get('operator-settings-save').disabled,false);
  server={...server,revision:'rev-2',parameters:pendingParameters()};
  await submit();
  let request=requests.at(-1),body=JSON.parse(request.options.body);
  assert.deepStrictEqual(body,{revision:'rev-1',changes:{volume:80}});
  assert.strictEqual(request.options.headers['If-Match'],'rev-1');
  assert.strictEqual(request.options.headers['x-operator-csrf'],'test-csrf-only');
  assert(text(get('operator-settings-fields')).includes('Сохранено')); assert(text(get('operator-settings-fields')).includes('Со следующего воспроизведения'));
  assert(text(get('operator-settings-fields')).includes('Сейчас: 100 %'),'saved does not claim applied');
  assert.strictEqual(get('operator-settings-save').disabled,true);
  input(0,101);const previousCount=requests.length;await submit();
  assert.strictEqual(requests.length,previousCount,'out-of-range value is not sent');
  assert.strictEqual(get('operator-setting-0').attributes['aria-invalid'],'true');
  assert(get('operator-setting-0').focused);
  input(0,80);input(1,.93);input(2,false);input(3,'wave');
  server={...server,revision:'rev-3',parameters:server.parameters.map(p=>p.key==='gain'?{...p,value:.93}:p.key==='enabled'?{...p,value:false}:p.key==='mode'?{...p,value:'wave'}:p)};
  await submit();body=JSON.parse(requests.at(-1).options.body);
  assert.deepStrictEqual(body.changes,{gain:.93,enabled:false,mode:'wave'},'typed batch, increment is not a quantizer');
  const countBeforeDefaults=requests.length;click('operator-settings-defaults');
  assert.strictEqual(requests.length,countBeforeDefaults,'defaults are draft until save');
  assert.strictEqual(get('operator-setting-0').value,'100');
  assert.strictEqual(get('operator-setting-4').disabled,true);
  input(0,70);status=409;await submit();
  assert.strictEqual(get('operator-setting-0').value,'70','conflict preserves draft');
  assert.strictEqual(get('operator-settings-conflict').hidden,false);
  assert.strictEqual(get('operator-settings-save').disabled,true);
  assert.strictEqual(get('operator-settings-keep').hidden,true,'stale revision cannot be blindly retried');
  status=200;server={...server,revision:'rev-4',parameters:server.parameters.map(p=>p.key==='volume'?{...p,value:90}:p)};
  await click('operator-settings-refresh');
  assert.strictEqual(get('operator-setting-0').value,'70','refresh preserves draft');
  assert.strictEqual(get('operator-settings-save').disabled,true);
  assert.strictEqual(get('operator-settings-keep').hidden,false);
  click('operator-settings-keep');
  assert.strictEqual(get('operator-settings-save').disabled,false);
  status=422;fields={volume:'Громкость вне предела.'};await submit();
  assert(text(get('operator-setting-0-error')).includes('вне предела'));
  assert.strictEqual(get('operator-setting-0').attributes['aria-invalid'],'true');
  assert.strictEqual(JSON.parse(requests.at(-1).options.body).revision,'rev-4');
  status=200;fields=null;await click('operator-settings-discard');
  assert.strictEqual(get('operator-setting-0').value,'90');
  assert.strictEqual(get('operator-settings-save').disabled,true);
  input(0,85);let release;hold=new Promise(resolve=>release=resolve);
  const countBeforeSave=requests.length,one=submit();await submit();
  assert.strictEqual(requests.length,countBeforeSave+1,'double submit sends one PATCH');
  assert.strictEqual(get('operator-setting-0').disabled,true);
  server={...server,revision:'rev-5',parameters:server.parameters.map(p=>p.key==='volume'?{...p,value:85}:p)};hold=null;release();await one;
  input(0,85);assert.strictEqual(get('operator-settings-save').disabled,true,'reverting an edit removes draft');
  server={...server,revision:'rev-6',parameters:server.parameters.map(p=>p.key==='volume'?{...p,value:95}:p)};await click('operator-settings-refresh');
  assert.strictEqual(get('operator-setting-0').value,'95','a reverted edit cannot hide a later server value');
  input(0,75);status=401;await click('operator-settings-refresh');
  assert(text(get('operator-settings-error')).includes('Нет доступа'));
  assert.strictEqual(get('operator-setting-0').disabled,true);
  assert.strictEqual(get('operator-setting-0').value,'75');
  status=503;await click('operator-settings-refresh');
  assert(text(get('operator-settings-error')).includes('сейчас недоступны'));
  assert.strictEqual(get('operator-settings-refresh').disabled,false);
  assert(text(get('operator-settings-status')).includes('Результат не подтверждён'),'unavailable response never falsely claims a PATCH was not applied');
  status=200;await click('operator-settings-refresh');
  assert.strictEqual(get('operator-setting-0').value,'75');
  assert.strictEqual(get('operator-settings-save').disabled,false,'same revision reconnect keeps draft without conflict');
  let prevented=false;windowListeners.beforeunload({preventDefault(){prevented=true;}});assert(prevented,'leaving warns about unsaved draft');
  server={...server,parameters:[...server.parameters,{key:'future',label:'Будущая настройка',type:'unknown',value:'hidden',group:'audio'}]};
  await click('operator-settings-refresh');
  assert.strictEqual(get('operator-setting-5').disabled,true,'unknown metadata type cannot be submitted');
  assert(text(get('operator-settings-fields')).includes('Этот тип настройки не поддерживается'));
  await click('operator-settings-discard');
  const chunk = (key,label) => ({key,label,group:'audio',type:'integer',value:240,default:240,min:80,max:480,step:20,supported:true,applied_value:240,status:'applied',apply_mode:'next_turn'});
  server={...server,parameters:[...server.parameters,chunk('tts.max_chunk_chars','Размер блока'),chunk('tts.first_chunk_chars','Первый блок')]};
  await click('operator-settings-refresh');
  input(6,160);
  const beforePair=requests.length;await submit();
  assert.strictEqual(requests.length,beforePair,'invalid combined chunk limits never send a request');
  assert.strictEqual(get('operator-setting-7').attributes['aria-invalid'],'true');
  assert(text(get('operator-setting-7-error')).includes('не должен быть больше'));
  input(7,160);
  await submit();
  assert.deepStrictEqual(JSON.parse(requests.at(-1).options.body).changes,{'tts.max_chunk_chars':160,'tts.first_chunk_chars':160});
  assert(requests.every(r=>r.options.credentials==='same-origin'&&r.options.cache==='no-store'));
  assert(requests.every(r=>r.url==='/stand/operator/settings'&&['GET','PATCH'].includes(r.options.method)),'no host or restart commands');
  assert(!fs.readFileSync('app/foundation/console/operator-settings.js','utf8').includes('innerHTML'));
  const opHtml=fs.readFileSync('app/foundation/console/operator.html','utf8');
  const phoneHtml=fs.readFileSync('app/foundation/console/index.html','utf8');
  assert(!opHtml.includes('id="operator-settings"')&&!opHtml.includes('operator-settings.js'));
  assert(phoneHtml.includes('id="operator-settings"')&&phoneHtml.includes('operator-settings.js')&&phoneHtml.includes('operator-settings.css'));
  console.log('operator settings: typed batch, validation, truthful application, unsupported controls, defaults draft, conflict/rebase/discard, 422/401/503, double-submit and safe requests passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
