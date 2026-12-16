'use strict';
// Exercise the live renderer, guide and support banner with an owned synthetic snapshot.
// Do not expose visitor text, fake a press, or depend on the rest of the diagnostic VM.
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const dir = process.argv[2] || 'app/foundation/console';
const source = fs.readFileSync(dir + '/console.js','utf8');
const phone = fs.readFileSync(dir + '/phone.js','utf8');
const fields = {};
const element = () => ({dataset:{}, children:[], append(...items){this.children.push(...items);},
  replaceChildren(...items){this.children=items;}, toggleAttribute(){}});
const $ = id => (fields[id] ||= element());
const context = vm.createContext({$, mic:null, micStarting:false, audioRetry:null,
  document:{createElement:element, querySelector:()=>({hidden:false})},
  microphoneAccepting:()=>false, buttonLegendSummary:()=>'', channels:{},
  connected:()=>true, canMutate:()=>true});
const include = (s,a,b) => {
  const start = s.indexOf('function '+a+'('), stop = s.indexOf('function '+b+'(',start);
  assert.ok(start>=0 && stop>start);
  vm.runInContext(s.slice(start,stop),context);
};
include(source,'interactionActive','sessionActionIsCurrent');
include(source,'interactionGuide','enqueuePCM');
include(phone,'renderChoices','renderMedia');
context.bridge = context;
function draw(up,enabled,{node='wellbeing_check',support='listen',kind='help_button',
  level='provisional',actual=enabled,prompt='',stale=false}={}) {
  const state = {session:{node,state:'ACTIVE',handset_up:up,enabled_buttons:enabled},
    simulator:{session:{node:stale?'root_menu':node,interaction_active:true},
      admission:{input_ready:true,connected:true},prompt:{text:prompt},
      devices:{buttons:actual.map(id=>({id,enabled:true}))}},
    canonical_state:{mode:node,support_question:support,
      support_alert:{kind,level,message:'PRIVATE_CONTENT',adult_acknowledged:true}}};
  context.state = state;
  context.simulator = state.simulator;
  context.updateGuide(state,{});
  context.renderInstruction({inputReady:true});
  assert.ok(!$('phone-support-alert').textContent.includes('PRIVATE_CONTENT'));
  return $('phone-choices').children.map(li=>[li.dataset.slot,li.children[1].textContent]);
}
const back = [['7','Назад']];
assert.deepEqual(draw(true,[5,7]),[['5','Повторить подсказку'],...back]);
assert.equal($('phone-instruction').textContent,'Чем тебе помочь?');
assert.match($('guide-text').textContent,/Расскажи, чем тебе помочь.*нажми стрелочку/);
assert.equal($('phone-support-alert').textContent,'Ребёнок нажал помощь');
assert.equal($('phone-support-alert').dataset.level,'provisional');
assert.deepEqual(draw(true,[7],{prompt:'Текущая подсказка'}),back);
assert.equal($('phone-instruction').textContent,'Текущая подсказка');
assert.deepEqual(draw(true,[5,7],{actual:[7],support:'clarify'}),back);
assert.deepEqual(draw(false,[7]),back);
assert.equal($('phone-instruction').textContent,'Подними трубку, чтобы поговорить');
assert.match($('guide-text').textContent,/Подними трубку.*нажми стрелочку/);
assert.deepEqual(draw(true,[5,7],{stale:true}),[]);
assert.match($('phone-instruction').textContent,/обновятся кнопки/);
draw(true,[1,2,3,4,5,6,7],{node:'root_menu'});
assert.equal($('phone-support-alert').hidden,true);
assert.equal($('phone-support-alert').textContent,'');
draw(true,[7],{kind:'help_shared',level:'non_critical'});
assert.equal($('phone-support-alert').dataset.level,'non_critical');
assert.match($('phone-support-alert').textContent,/Телефон не заблокирован/);
draw(true,[],{node:'safety_stop',kind:'urgent_safety',level:'urgent'});
assert.equal($('phone-support-alert').dataset.level,'urgent');
assert.match($('phone-support-alert').textContent,/Подтверждение взрослого не получено/);
console.log('console_help_phone_regression: PASS');
