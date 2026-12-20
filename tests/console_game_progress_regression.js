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
console.log('quiz guide displays rounds 1–8 and all five light games retain contextual exit guidance');
