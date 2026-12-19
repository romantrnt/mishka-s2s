'use strict';
const assert = require('assert'), fs = require('fs'), vm = require('vm');
const source = fs.readFileSync('app/foundation/console/console.js', 'utf8');
const fields = Object.fromEntries(['story-id','story-playback','story-last-event','story-checkpoint','story-playback-badge'].map(id => [id, {}]));
const context = vm.createContext({$: id => fields[id]});
vm.runInContext(source.slice(source.indexOf('function renderStoryStatus('), source.indexOf('function eventSummary(')), context);
for (const [node, expected] of [['personal_story_theme','menu'],['personal_story_generating','preparing'],['personal_story_playing','playing'],['story_pause_announcement','pausing'],['story_paused','paused'],['story_resume_announcement','resuming'],['fixed_story_playing','playing'],['root_menu','inactive'],['session_closed','inactive']]) {
  context.renderStoryStatus({session:{node}, canonical_state:{active_story_id: node.includes('personal_story') ? 'PERSONAL_STORY' : undefined}});
  assert.strictEqual(fields['story-playback-badge'].textContent, expected.toUpperCase(), node);
}
assert.strictEqual(fields['story-id'].textContent, '—', 'new session must not retain the previous story');
for(const phase of ['accepted','preparing','playing']) {
 context.renderStoryStatus({session:{node:'personal_story_playing'},canonical_state:{story_audio_phase:phase}});
 assert.strictEqual(fields['story-playback-badge'].textContent,phase.toUpperCase());
}
for (const confirmed of [false, true]) {
 const paused={session:{node:'story_paused'},canonical_state:{expected_inputs:confirmed?['button_6','button_7','handset_down']:['button_7','handset_down']}};
 context.renderStoryStatus(paused);
 assert.strictEqual(fields['story-playback-badge'].textContent,'PAUSED');
 assert.strictEqual(fields['story-playback'].textContent,confirmed?'paused · resume available':'paused · checkpoint pending');
}
context.interactionActive=()=>true;
vm.runInContext(source.slice(source.indexOf('function storyTopicQuestion('),source.indexOf('function buttonGuide(')),context);
vm.runInContext(source.slice(source.indexOf('function interactionGuide('), source.indexOf('function enqueuePCM(')),context);
const unknown={session:{node:'story_paused'},canonical_state:{expected_inputs:['button_7','handset_down']}};
assert(context.interactionGuide(unknown,{})[1].includes('Место в сказке ещё не подтверждено'));
assert(context.interactionGuide(unknown,{})[1].includes('нажми стрелочку и выбери сказку заново'));
assert(!context.interactionGuide(unknown,{})[1].includes('6 — продолжить'));
const confirmed={session:{node:'story_paused'},canonical_state:{expected_inputs:['button_6','button_7','handset_down']}};
assert(context.interactionGuide(confirmed,{})[1].includes('6 — продолжить сказку; чтобы выйти из сказки, нажми стрелочку'));
assert(!context.interactionGuide(confirmed,{})[1].includes('Дослушай'));

for (const node of ['fixed_story_playing','personal_story_generating','personal_story_playing','story_paused','awaiting_handset']) {
 const hint=context.interactionGuide({session:{node},canonical_state:{}},{})[1];
 assert.match(hint,/нажми стрелочку/,`${node}: back is a short press`);
 assert.doesNotMatch(hint,/удерживай/,`${node}: do not teach a game hold`);
}
for (const phase of ['accepted','preparing']) {
 const hint=context.interactionGuide({session:{node:'personal_story_playing'},canonical_state:{story_audio_phase:phase}},{})[1];
 assert.match(hint,/нажми стрелочку/);
}
for (const field of ['personal_story_checkpoint_pending','public_story_checkpoint_pending']) {
 const hint=context.interactionGuide({session:{node:'story_paused'},canonical_state:{[field]:true}},{})[1];
 assert.match(hint,/нажми стрелочку/);
 assert.doesNotMatch(hint,/6 — продолжить/,'pending checkpoint must not advertise resume');
}
for (const node of ['game_menu','fixed_story_menu','personal_story_theme','schedule_weather','support_menu']) {
 const hint=context.interactionGuide({session:{node},canonical_state:{scene_menu_descriptor:{scene:node,items:[{slot:1,title:'Проверочный вариант'}],buttons:[1,7]}}},{})[1];
 assert.match(hint,/Чтобы вернуться, нажми стрелочку/);
 assert.doesNotMatch(hint,/удерживай/);
}
for (const game of ['free_lights','quiz','repeat_pattern','odd_one_out','word_game','catch_light','find_pair','press_together']) {
 const hint=context.interactionGuide({session:{node:'game_active'},canonical_state:{active_game_id:game,game_audio_stage:'playing',game_seven_action:game==='quiz'?'play':'hold'}},{})[1];
 assert.match(hint,/удерживай стрелочку, пока не загорятся все кнопки/,'active games keep their hold-to-exit behavior');
 if(game==='quiz')assert.match(hint,/Для ответа 7 коротко нажми и отпусти/,'quiz short 7 remains an answer');
}

console.log('story status: authored/recorded playback, pause/resume, completion and new-session reset passed');
