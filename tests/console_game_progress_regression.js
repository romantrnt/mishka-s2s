'use strict';
const assert=require('assert'),fs=require('fs'),vm=require('vm');
const source=fs.readFileSync(process.argv[2]||'app/foundation/console/console.js','utf8');
const context=vm.createContext({});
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
