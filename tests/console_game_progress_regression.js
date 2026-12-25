'use strict';
const assert=require('assert'),fs=require('fs'),vm=require('vm');
const source=fs.readFileSync(process.argv[2]||'app/foundation/console/console.js','utf8');
const context=vm.createContext({});
// The live guide uses the same canonical 18-channel presentation mapping as the keypad.
vm.runInContext(source.slice(0,source.indexOf('const LED_COLORS =')),context);
vm.runInContext(source.slice(source.indexOf('function interactionActive('),source.indexOf('function sessionActionIsCurrent(')),context);
vm.runInContext(source.slice(source.indexOf('function interactionGuide('),source.indexOf('function updateGuide(')),context);
for(let round=0;round<8;round++){
 const state={session:{node:'game_active',state:'ACTIVE',handset_up:true},canonical_state:{active_game_id:'quiz',game_audio_stage:'playing',game_round:round,game_seven_action:'play'}};
 const [title,hint]=context.interactionGuide(state,{});
 assert.strictEqual(title,'Вопросы Мишки');
 assert(hint.startsWith(`Вопрос ${round+1} из 8.`),'the bounded zero-based panel round reaches the visible guide');
 assert(hint.includes('Для ответа 7 коротко нажми и отпусти.'));
 state.canonical_state.game_seven_action='hold';
 assert.doesNotMatch(context.interactionGuide(state,{})[1],/Для ответа 7/);
}
for (const [id,fragment] of Object.entries({
 free_lights:'чтобы стереть', catch_light:'он остановится', find_pair:'останется цифра',
 press_together:'Держи один огонёк', repeat_pattern:'Теперь твоя очередь'
})) {
 const game={mode:'game_active',active_game_id:id,game_light_rules:true,game_audio_stage:'playing',game_phase:'playing',
   game_seven_action:['free_lights','repeat_pattern'].includes(id)?'play':'back'};
 const state={session:{node:'game_active',state:'ACTIVE',handset_up:false}, canonical_state:game};
 for (const physical of [false,true]) {
  if (physical) {
   delete state.simulator;
   state.transport={hardware:{acceptance:'physical'}};
  } else state.simulator={session:{interaction_active:true,node:'game_active'}};
  const hint=context.interactionGuide(state,{})[1];
  assert(hint.includes(fragment));
  assert(hint.includes(game.game_seven_action==='back'?'нажми стрелочку':'удерживай стрелочку'));
  game.game_exit_hold={phase:'pending',step:0};
  assert(!context.interactionGuide(state,{})[1].includes(fragment));
  delete game.game_exit_hold;
 }
}
for(const physical of [false,true]){
 const g={mode:'game_active',game_light_rules:true,game_phase:'playing',game_audio_stage:'playing',game_seven_action:'back'};
 const state={session:{node:'game_active',state:'ACTIVE',handset_up:false},canonical_state:g};
 const frame={15:1,10:1};
 if(physical){
   state.transport={hardware:{acceptance:'physical'}};
   state.physical_lighting=frame;
 }else state.simulator={devices:{lighting:frame},session:{interaction_active:true,node:'game_active'}};
 const hint=()=>context.interactionGuide(state,{})[1];
 const fx=state.lighting_effects={effect:'idle'};
 g.active_game_id='find_pair';
 assert.match(hint(),/Один есть.*оставшийся.*нажми стрелочку/);
 frame[10]=0; assert.doesNotMatch(hint(),/Один есть/);
 frame[14]=1; assert.doesNotMatch(hint(),/Один есть/);
 frame[14]=0;frame[10]=1;fx.effect='wave';assert.doesNotMatch(hint(),/Один есть/);
 g.active_game_id='press_together';
 Object.assign(fx,{effect:'breathing',phase:'press_together',breathing_base_elements:[14],breathing_elements:[13]});
 assert.match(hint(),/Не отпускай.*пальцем.*нажми стрелочку/);
 assert.doesNotMatch(hint(),/с цифрой/);
 frame[14]=1; frame[10]=0;
 assert.match(hint(),/Не отпускай кнопку с цифрой.*пальцем нажми 2\..*нажми стрелочку/);
 frame[15]=2; assert.doesNotMatch(hint(),/с цифрой/);
 frame[15]=1; frame[14]=0; frame[10]=1;
 fx.breathing_base_elements=[];fx.breathing_elements=[9,10];
 assert.match(hint(),/Кнопки 3 и 4.*Держи один/);
 state.session.enabled_buttons=[2,4,7];assert.doesNotMatch(hint(),/Кнопки 3 и 4/);
 state.session.enabled_buttons=null;assert.doesNotMatch(hint(),/Кнопки 3 и 4/);
 delete state.session.enabled_buttons;fx.breathing_elements=[13];
 fx.breathing_base_elements=[];assert.doesNotMatch(hint(),/Не отпускай/);
 assert.match(hint(),/Держи один огонёк.*появится цифра/);
 fx.breathing_base_elements=[13];assert.doesNotMatch(hint(),/Не отпускай/);
 g.game_round=1;g.active_game_id='catch_light';
 assert.match(hint(),/следующий огонёк/);
 g.game_exit_hold={phase:'pending'};assert.doesNotMatch(hint(),/следующий огонёк/);delete g.game_exit_hold;
 fx.effect='idle';g.active_game_id='free_lights';g.game_seven_action='play';
 assert.match(hint(),/Добавь.*стереть/);
 g.active_game_id='repeat_pattern';assert.doesNotMatch(hint(),/Один есть|Добавь/);
}
console.log('quiz guide displays rounds 1–8 and all five light games retain contextual exit guidance');

// Older quiet games really use all 21 distinct pairs, and seven is a short
// contextual answer or a held exit. The web guide must not project only
// the old four-key tutorial subset (physical and simulator are identical).
const fill=[14,13,10,9,6,3,1], digit=[15,12,11,8,7,2,0];
let missing=[], falseClaims=[], pairChecks=0, collectedChecks=0;
for(const physical of [true,false])for(let a=1;a<=7;a++)for(let b=a+1;b<=7;b++){
 const frame=Object.fromEntries(Array.from({length:18},(_,i)=>[i,0]));
 const g={mode:'game_active',active_game_id:'press_together',game_light_rules:true,game_audio_stage:'playing',game_phase:'playing',game_seven_action:'play'};
 const state={session:{node:'game_active',state:'ACTIVE',handset_up:false,enabled_buttons:[1,2,3,4,5,6,7]},canonical_state:g,lighting_effects:{effect:'breathing',phase:'press_together',breathing_base_elements:[],breathing_elements:[fill[b-1],fill[a-1]]}};
 if(physical){state.physical_lighting=frame;state.transport={hardware:{acceptance:'physical'}}}
 else state.simulator={devices:{lighting:frame},session:{interaction_active:true,node:'game_active'}};
 const hint=()=>context.interactionGuide(state,{})[1];const fx=state.lighting_effects;
 const pair=()=>Array.from(context.currentLightPair(state));
 pairChecks++;
 if(String(pair())!==`${a},${b}`||!hint().includes(`Кнопки ${a} и ${b}.`))missing.push(`${physical?'physical':'simulator'} pair ${a},${b}`);
 // Both ordered held/partner roles, including a real held numeral 5,6 or7.
 for(const [held,other] of [[a,b],[b,a]]){
  fx.breathing_base_elements=[fill[held-1]];fx.breathing_elements=[fill[other-1]];
  frame[fill[held-1]]=1;frame[digit[held-1]]=1;
  pairChecks++;
  if(String(pair())!==`${held},${other}`||!hint().includes(`Не отпускай кнопку с цифрой! Другим пальцем нажми ${other}.`))missing.push(`${physical?'physical':'simulator'} held ${held},${other}`);
  frame[digit[held-1]]=2;
  assert.doesNotMatch(hint(),/кнопку с цифрой/,'wire colour is not a logical white digit');
  frame[digit[held-1]]=0;frame[fill[held-1]]=0;
 }
 // Public controls may disappear on a new owner or while hold-7 is pending.
 state.session.enabled_buttons=[1,2,3,4,5,6,7].filter(v=>v!==a);
 assert.deepStrictEqual(pair(),[]);
 state.session.enabled_buttons=[1,2,3,4,5,6,7];
 g.game_exit_hold={phase:'pending',step:0};assert.deepStrictEqual(pair(),[]);delete g.game_exit_hold;
 fx.breathing_base_elements=[];fx.breathing_elements=[fill[a-1],5];assert.deepStrictEqual(pair(),[],'compensation is never a separate gameplay answer');
 // Actual found numeral and remaining colour must also work in either role.
 g.active_game_id='find_pair';Object.assign(fx,{effect:'idle',phase:'idle'});
 for(const [found,other] of [[a,b],[b,a]]){
  frame[digit[found-1]]=1;frame[fill[other-1]]=1;
  collectedChecks++;
  if(!hint().includes('Один есть! Нажми на оставшийся огонёк.'))missing.push(`${physical?'physical':'simulator'} found ${found},${other}`);
  const extra=[1,2,3,4,5,6,7].find(v=>v!==found&&v!==other);
  frame[digit[extra-1]]=1;if(/Один есть/.test(hint()))falseClaims.push(`extra mark ${found},${other},${extra}`);frame[digit[extra-1]]=0;
  state.session.enabled_buttons=[found];if(/Один есть/.test(hint()))falseClaims.push(`disabled ${other}`);state.session.enabled_buttons=[1,2,3,4,5,6,7];
  frame[digit[found-1]]=0;frame[fill[other-1]]=0;
 }
}
assert.deepStrictEqual([missing.length,falseClaims.length],[0,0],`missing ${missing.length} real pair/role projections, ${falseClaims.length} false claims`);
console.log(`all 21 pairs in both modes: ${pairChecks} pair/held and ${collectedChecks} collected projections`);
