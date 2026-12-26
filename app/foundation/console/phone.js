// No scenario state lives here. The adapter sends physical gestures and renders
// the canonical simulator projection; media remains owned by console.js.
class DeviceInput {
  constructor({send, snapshot, enabled, change, error, clock = () => performance.now()}) {
    Object.assign(this,{send,snapshot,enabled,change,error,clock});
    this.active=new Map();this.pending=new Map();this.counter=0;
    this.instance=Math.random().toString(36).slice(2)+Date.now().toString(36);
  }
  scope() {const s=this.snapshot();return JSON.stringify([s?.instance_id,s?.epoch,s?.session?.session_id,s?.session?.context_generation,s?.session?.node]);}
  body(id,record,press,extra={}) {return {action:'button',button_id:id,press,epoch:record.epoch,gesture_id:record.gesture,...extra};}
  forget(id,record) {
    const pending=this.pending.get(id);pending?.delete(record);
    if(!pending?.size)this.pending.delete(id);this.change();
  }
  recover(id,record) {
    if(record.recovering)return record.recovering;
    record.cancelled=true;
    record.recovering=this.send(this.body(id,record,'release',{cancelled:true})).then(()=>this.forget(id,record))
      .finally(()=>{record.recovering=null;});
    return record.recovering;
  }
  press(id,owner=null) {
    if(this.active.has(id)||!this.enabled(id))return false;
    const prior=[...(this.pending.get(id)||[])];
    if(prior.length>=2){this.error(new Error('Отпускание кнопки ещё не подтверждено.'));return false;}
    const record={at:this.clock(),epoch:this.snapshot()?.epoch,scope:this.scope(),owner,gesture:`${this.instance}:${++this.counter}`};
    record.dispatched=new Promise(resolve=>{record.didDispatch=resolve;});
    this.active.set(id,record);this.change(id);
    (async()=>{
      try {
        for(const old of prior)await this.recover(id,old);
        if(record.scope!==this.scope()||!this.enabled(id)||record.cancelled){record.didDispatch(false);return;}
        const receipt=this.send(this.body(id,record,'press'));
        record.didDispatch(true);
        await receipt;
      } catch(error) {
        this.error(error);record.didDispatch(false);
        if(this.active.get(id)===record)this.release(id,true);
        else if(this.pending.get(id)?.has(record))this.recover(id,record).catch(this.error);
      } finally {
        if(record.cancelled&&this.active.get(id)===record){this.active.delete(id);this.change();}
      }
    })();
    return true;
  }
  release(id,cancelled=false,owner=null) {
    const record=this.active.get(id);if(!record||(owner!==null&&record.owner!==owner))return Promise.resolve();
    this.active.delete(id);record.cancelled=cancelled;this.change();
    if(!this.pending.has(id))this.pending.set(id,new Set());this.pending.get(id).add(record);
    const duration=Math.min(120000,Math.max(0,Math.round(this.clock()-record.at)));
    return (async()=>{
      if(!await record.dispatched){this.forget(id,record);return;}
      try {
        if(!record.cancelled&&id!==7&&duration>=600)
          await this.send(this.body(id,record,duration>=5000?'long_hold':'hold',{duration_ms:duration}));
      } catch(error){record.cancelled=true;this.error(error);}
      try {
        await this.send(this.body(id,record,'release',record.cancelled?{cancelled:true}:{}));
        this.forget(id,record);
      } catch(error){record.cancelled=true;this.error(error);}
    })();
  }
  cancel() {
    const pending=[...this.pending].map(([id,records])=>[id,[...records]]);
    for(const id of [...this.active.keys()])this.release(id,true);
    for(const [id,records] of pending)for(const record of records)
      this.recover(id,record).catch(this.error);
  }
  pressed() {return new Set(this.active.keys());}
}

function mountPhone() {
  const $=id=>document.getElementById(id);
  document.getElementById("phone-stage")?.addEventListener?.("mishka-view",e=>model?.setView?.(e.detail));
  const modes={
    idle:'Ожидание',profile_ready:'Готов к началу',menu_ready:'Меню готово',root_menu:'Главное меню',
    game_menu:'Выбор игры',game_active:'Игра',fixed_story_menu:'Выбор записанной сказки',fixed_story_playing:'Записанная сказка',
    personal_story_theme:'Выбор истории',personal_story_generating:'Подготовка истории',personal_story_playing:'История',
    story_paused:'Сказка на паузе',story_pause_announcement:'Переход к паузе',story_resume_announcement:'Возвращение к сказке',
    story_speech_analysis:'Обработка команды к сказке',bear_dialogue:'Разговор с Мишкой',support_menu:'Клиника и полезные фразы',support_intake:'Разговор о самочувствии',
    wellbeing_check:'Помощь',safety_stop:'Безопасная остановка',schedule_weather:'День и планы',awaiting_handset:'Ожидание трубки',
    anonymous_visual:'Гостевой режим без звука',automatic_mood_check:'Вопрос о настроении',complaint_intake:'Рассказ о самочувствии',
    dialogue_memory_expired:'Контекст разговора завершён',dialogue_suspended_ram:'Разговор приостановлен',
    exhibition_age_complete:'Возраст выбран',exhibition_age_hint:'Подсказка выбора возраста',exhibition_age_prompt:'Вопрос о возрасте',exhibition_age_selection:'Выбор возраста',
    exhibition_introduction:'Знакомство',exhibition_menu_repeat_listen:'Ожидание ответа о меню',exhibition_menu_repeat_prompt:'Повтор меню',
    exhibition_menu_replay_buttons:'Подсказка кнопок',exhibition_menu_tutorial_buttons:'Знакомство с кнопками',exhibition_menu_tutorial_intro:'Объяснение меню',
    exhibition_menu_tutorial_prompt:'Подсказка меню',exhibition_menu_wave:'Световая подсказка меню',exhibition_name_capture:'Ожидание имени',
    exhibition_name_question:'Вопрос об имени',exhibition_onboarding_complete:'Знакомство завершено',fixed_story_choice_wave:'Подсветка выбора сказки',
    mood_report:'Ответ о настроении',personal_story_validating:'Проверка новой сказки',personal_welcome_listen:'Ожидание ответа на приветствие',
    schedule_navigation:'Навигация по планам',session_closed:'Сеанс закрыт',soft_end:'Завершение сеанса',story_suspended_ram:'Сказка приостановлена',
    visual_welcome:'Приветствие без звука',voice_welcome:'Приветствие',
  };
  const modeLabel=code=>(code&&Object.hasOwn(modes,code))?modes[code]:(code||'ожидание');
  const bridge=window.MishkaConsole;
  const stage=$('phone-stage'),tools=$('phone-tools');
  const keys=new Map([...document.querySelectorAll('[data-phone-key]')].map(element=>[Number(element.dataset.phoneKey),element]));
  const pointers=new Map();
  const channels={1:[14,15],2:[13,12],3:[10,11],4:[9,8],5:[6,7],6:[3,2,4,5],7:[1,0,17,16]};
  let state=null,simulator=null,model=null,rendererGeneration=0,handsetPending=null,handsetGeneration=0;
  let journalCursor=0,journalInFlight=false,journalItems=[],mediaTimer=null,stopped=false,lastEpoch=null;
  let microphoneError='',drawerReturn=null;
  let sessionPending=null;
  const sessionButtons={start:$('phone-start'),end:$('phone-end'),skip_interview:$('phone-skip-interview')};
  const sessionScope=action=>({action,instance_id:simulator?.instance_id,epoch:simulator?.epoch,session_id:simulator?.session?.session_id,context_generation:simulator?.session?.context_generation,
    ...(['skip_interview','enable_audio'].includes(action)?{state_version:simulator?.session?.state_version}:{})});
  const sameSessionScope=body=>body&&JSON.stringify(body)===JSON.stringify(sessionScope(body.action));
  const connected=()=>Boolean(bridge.media().connected&&!bridge.media().authBlocked);
  const canMutate=()=>Boolean(connected()&&bridge.media().inputReady&&simulator?.admission?.input_ready&&simulator?.admission?.connected);
  const showError=error=>{$('phone-error').textContent=String(error?.message||error);$('phone-error').hidden=false;};
  const send=async (body,path='/stand/simulator/action')=>{
    if(!simulator)return null;
    if(bridge.media().authBlocked)throw new Error('Доступ отклонён. Обновите страницу и войдите снова.');
    const value=await bridge.post(path,{...(path.endsWith('/action')?{epoch:simulator?.epoch}:{}),...body});
    if(!value)return null;
    if(value.state?.simulator && bridge.acceptSnapshot(value.state))bridge.render(value.state);
    if(value.result?.error)throw new Error(value.result.error.message||value.result.error.code);
    $('phone-error').hidden=true;
    return value;
  };
  let lastQuizWakeKey=null;
  let tapToneCtx=null;
  function playSoftTapTone(id) {
    try {
      if(!bridge.media().audioReady)return;
      const AC=window.AudioContext||window.webkitAudioContext;
      if(!AC)return;
      if(!tapToneCtx||tapToneCtx.state==='closed')tapToneCtx=new AC();
      if(tapToneCtx.state==='suspended')tapToneCtx.resume().catch(()=>{});
      const now=tapToneCtx.currentTime;
      const osc=tapToneCtx.createOscillator();
      const gain=tapToneCtx.createGain();
      const freqs=[392,440,494,523,587,659,740];
      osc.type='triangle';
      osc.frequency.setValueAtTime(freqs[(id-1)%7]||440,now);
      osc.frequency.exponentialRampToValueAtTime((freqs[(id-1)%7]||440)*0.86,now+0.045);
      gain.gain.setValueAtTime(0.04,now);
      gain.gain.exponentialRampToValueAtTime(0.0001,now+0.05);
      osc.connect(gain);gain.connect(tapToneCtx.destination);
      osc.start(now);osc.stop(now+0.055);
    } catch {}
  }
  function triggerQuizWakeAnimation() {
    keys.forEach((key,id)=>{
      if(key.dataset.readyWakeTimer){clearTimeout(Number(key.dataset.readyWakeTimer));}
      key.removeAttribute('data-ready-wake');
      const delay=(id-1)*28;
      const t=setTimeout(()=>{
        key.dataset.readyWake='true';
        setTimeout(()=>{if(key.dataset.readyWake==='true')key.removeAttribute('data-ready-wake');},420);
      },delay);
      key.dataset.readyWakeTimer=String(t);
    });
  }
  const input=new DeviceInput({
    send,snapshot:()=>simulator,
    enabled:id=>canMutate()&&Boolean(simulator.devices.buttons.find(key=>key.id===id)?.enabled),
    change:pressed=>{
      // A keyboard or screen-reader gesture must unlock a later invitation just
      // like a pointer. Never wait here, request the mic or enable session audio.
      if(pressed && !bridge.media().audioReady) bridge.unlockAudio().catch(()=>{});
      else if(pressed && state?.session?.handset_up && state.canonical_state?.silent_mode!==true)
        playSoftTapTone(pressed);
      renderMechanical();
    },
    error:showError
  });
  function renderMechanical() {
    const pressed=input.pressed();
    const observer=!simulator&&observerGuide();
    const guide=observer || (canMutate()&&typeof state!=='undefined'&&state?.session ? bridge.buttonGuide?.(state) : null);
    const labels=guide?.labels;
    const scene=typeof state!=='undefined'&&state?.canonical_state;
    const observation=deviceObservation();
    const pair=guide && !guide.stale && scene?.active_game_id==='press_together'
      ? bridge.currentLightPair?.(state) || [] : [];
    const gameExit=Boolean(guide && !guide.stale && scene?.mode==='game_active'
      && ['play','hold'].includes(scene.game_seven_action));
    const fresh=typeof state!=='undefined'&&state&&connected()&&bridge.media().inputReady;stage._clinicFrame={...observation,silentMode:fresh&&typeof scene?.silent_mode==='boolean'?scene.silent_mode:null};stage.dispatchEvent(new Event('clinic-device'));model?.update(simulator,pressed,typeof state!=='undefined'?state?.lighting_effects:null);
    for(const [id,key] of keys) {
      const canonical=simulator?.devices?.buttons?.find(item=>item.id===id);
      const down=pressed.has(id)||Boolean(canonical?.pressed);
      key.dataset.pressed=String(down);key.setAttribute('aria-pressed',String(down));
      key.disabled=!canMutate()||!canonical?.enabled;
      const back=id===7 && Boolean(guide?.back) && (Boolean(observer)||!key.disabled);
      key.dataset.back=String(back);
      key.dataset.pair=String(pair.includes(id) && (Boolean(observer)||!key.disabled));
      // Digit seven remains a game answer. The unlit marking above it
      // describes the second action available by holding the button.
      key.dataset.exit=String(id===7 && !back && (Boolean(observer)||!key.disabled) && gameExit);
      const label=(back?'Стрелочка, клавиша 7':'Кнопка '+id)+(labels?.[id]?', '+labels[id]:'')+(observer?', на телефоне':key.disabled?', недоступна':'');
      if(key.title!==label)key.title=label;
      if(key.getAttribute?.('aria-label')!==label)key.setAttribute('aria-label',label);
      const lighting=observation.ordered?observation.lights:(simulator?.devices?.lighting||((typeof state!=='undefined'&&!simulator)?state?.physical_lighting:null));
      key.dataset.fill=String(lighting?.[channels[id][0]]===1);
      key.dataset.digit=String(lighting?.[channels[id][1]]===1);
      key.dataset.symbol=String(lighting?.[channels[id][2]]===1);
      const effect=typeof state!=='undefined'?state?.lighting_effects:null;
      const fades=effect?.effect==='breathing'&&effect?.phase==='handset_required'
        &&effect?.breathing_elements?.some(element=>channels[id].slice(1,3).includes(element));
      key.dataset.invitation=String(Boolean(fades));
      const contactMs=effect?.phase==='press_together'
        ? effect.last_frame?.transition_overrides_ms?.[channels[id][1]] : null;
      key.style?.setProperty?.('--indicator-fade-ms', `${fades?effect.transition_ms:contactMs??160}ms`);
    }
    const cs=(typeof state!=='undefined'?state?.canonical_state:null)||simulator?.canonical_state;
    if(simulator&&cs?.mode==='game_active'&&cs?.active_game_id==='quiz'&&cs?.game_audio_stage==='playing') {
      const wakeKey=`${cs.game_round||0}:${cs.state_version||0}`;
      if(lastQuizWakeKey!==wakeKey&&lastQuizWakeKey!==`done:${cs.game_round||0}`) {
        lastQuizWakeKey=`done:${cs.game_round||0}`;
        triggerQuizWakeAnimation();
      }
    } else if(cs?.game_audio_stage!=='playing') {
      lastQuizWakeKey=null;
    }
  }
  function deviceObservation() {
    const currentState=typeof state==='undefined'?null:state;
    const fresh=Boolean(currentState&&typeof connected==='function'&&connected()&&bridge.media().inputReady);
    const physical=!simulator&&currentState?.transport?.hardware?.acceptance==='physical';
    const order=currentState?.panel_order;
    const ordered=Boolean(physical&&order&&/^[a-f0-9]{16}$/.test(order.instance_id||'')&&Number.isSafeInteger(order.revision)&&order.revision>=0);
    const legacy={ordered:false,order:null,hookStatus:null,lightingStatus:null,handset:!fresh?'unknown':(simulator?.devices?.handset?.state??(typeof currentState?.session?.handset_up==='boolean'?(currentState.session.handset_up?'up':'down'):'unknown')),lights:!fresh?null:(simulator?.devices?.lighting??currentState?.physical_lighting??currentState?.lighting??null)};
    if(!physical||!ordered)return legacy;
    const v=fresh?state.physical_observation:null;
    const hook=v?.hook_status==='observed'&&['up','down'].includes(v.hook)?v.hook:'unknown';
    const lightingStatus=['commanded','write_fault','checking','unavailable'].includes(v?.lighting_status)?v.lighting_status:'unavailable';
    return {ordered:true,order,hookStatus:hook==='unknown'?(v?.hook_status==='reader_stale'?'reader_stale':'unavailable'):'observed',lightingStatus,handset:hook,lights:lightingStatus==='commanded'?state.physical_lighting??null:null};
  }
  function observerGuide() {
    if(simulator || typeof state==='undefined' || state?.transport?.hardware?.acceptance!=='physical')return null;
    const scene=state.canonical_state, session=state.session, health=bridge.health?.(), media=bridge.media(), observation=deviceObservation();
    if(observation.ordered&&(observation.handset==='unknown'||observation.lightingStatus!=='commanded'||bridge.readiness?.()?.ready!==true))return null;
    if(!connected() || !media.inputReady || media.reloadRequired || session?.state!=='ACTIVE'
        || scene?.mode!==session.node || scene.support_alert || health?.phone_connected!==true
        || health.status!=='ready' || health.software_runtime_usable!==true
        || health.audio_input_ready===false || health.audio_output_ready===false || health.audio?.status==='unavailable'
        || health.hid?.physical_ready===false || health.lighting?.status==='unavailable')return null;
    if(!scene || (session.handset_up===true ? scene.handset!=='up'
        : (session.handset_up!==false || scene.handset!=='down' || scene.silent_mode!==true)))return null;
    if(!['root_menu','menu_ready','game_menu','game_active','fixed_story_menu','personal_story_theme',
         'support_menu','awaiting_handset','schedule_weather'].includes(session.node))return null;
    // The labels come from the redacted snapshot. No virtual input owner or action grant.
    const guide=bridge.buttonGuide(state,true);
    if(guide.stale || !Array.isArray(session.enabled_buttons))return null;
    if(guide.heading && (Object.keys(guide.labels).length!==session.enabled_buttons.length
       || !session.enabled_buttons.every(id=>guide.labels[id])))return null;
    return guide;
  }
  function cleanup({preserveMedia=false,...options}={}) {handsetGeneration++;handsetPending=null;sessionPending=null;input.cancel();pointers.clear();if(!preserveMedia)bridge.cleanup(options);}
  async function sessionAction(action,body,connection=bridge.media().connection) {
    if(!sameSessionScope(body)||!bridge.sessionActionIsCurrent(body))return;
    const pendingStart=sessionPending?.action==='start'?sessionPending:null;
    if(action==='end') {
      cleanup();
      if(pendingStart&&!pendingStart.submitted){render();return;}
    } else if(sessionPending || !bridge.sessionActionIsCurrent(body))return;
    const ticket={action,submitted:false};sessionPending=ticket;render();
    try {
      if(action==='start'||action==='enable_audio'){
        const context=await bridge.unlockAudio();
        if(action==='enable_audio'&&context?.state!=='running')throw new Error('Браузер не разрешил звук. Нажми кнопку ещё раз.');
      }
      if(sessionPending!==ticket||!sameSessionScope(body)||!bridge.sessionActionIsCurrent(body)
          ||(action!=='end'&&(connection!==bridge.media().connection||!bridge.media().connected)))return;
      ticket.submitted=true;
      await send(body);
    } catch(error){if(sessionPending===ticket)showError(error);}
    finally{if(sessionPending===ticket){sessionPending=null;render();}}
  }
  async function handset() {
    if(handsetPending==='down' || !simulator)return;
    const down=handsetPending==='up'||simulator.devices.handset.state==='up';
    if(!down&&!canMutate())return;
    if(down)cleanup();
    const generation=++handsetGeneration;
    handsetPending=down?'down':'up';render();
    try {if(!down)await bridge.unlockAudio();if(generation!==handsetGeneration)return;await send({action:'handset',state:down?'down':'up'});}
    catch(error){if(generation===handsetGeneration)showError(error);}
    finally {if(generation===handsetGeneration){handsetPending=null;render();}}
  }
  async function reset() {if(!simulator)return;cleanup();try{await send({action:'reset'});}catch(error){showError(error);}}
  function renderChoices(guide) {
    const list=$('phone-choices');
    if(!list)return;
    const items=guide?.heading ? Object.entries(guide.labels) : [];
    const key=JSON.stringify([items,guide?.back]);
    // The media timer also runs while the user is reading. Keep the same DOM.
    if(list.dataset.items!==key){
      list.dataset.items=key;
      list.hidden=items.length===0;
      list.replaceChildren(...items.map(([slot,text])=>{
        const li=document.createElement('li'), n=document.createElement('b'), label=document.createElement('span');
        li.dataset.slot=slot;
        n.textContent=slot==='7'&&guide?.back?'← ':slot+' ';label.textContent=text;
        li.append(n,label);
        return li;
      }));
    }
    if(!items.length)return;
    // Follow an actual single lit digit. Group lighting or a wave is not a suggestion.
    const lighting=simulator?.devices?.lighting||(!simulator ? state.physical_lighting : null);
    const lit=Object.keys(channels).filter(id=>lighting?.[channels[id][1]]===1);
    const wave=['wave','wave_hold'].includes(state.lighting_effects?.effect)
      || ['fixed_story_choice_wave','exhibition_menu_wave'].includes(state.session.node);
    const marked=!wave && lit.length===1 ? lit[0] : '';
    // A waiting selection must not blink out between two light frames.
    const fx=state.lighting_effects;
    const day=state.session.node==='schedule_weather' && state.canonical_state?.mode===state.session.node;
    const pending=day ? ({schedule:'1',date:'2',weather:'3'})[state.canonical_state.pending_information_kind] : '';
    const answering=day && state.session.handset_up && fx?.effect==='breathing' && fx.phase==='day_answer'
      && fx.breathing_elements?.length===1 && ['preparing','queued','playing'].includes(state.audio_status);
    const selected=pending || (answering?['1','2','3'].find(id=>channels[id]?.[0]===fx.breathing_elements[0]):'');
    for(const li of list.children){
      li.toggleAttribute('data-lit',li.dataset.slot===marked);
      li.toggleAttribute('data-selected',li.dataset.slot===selected);
      if(li.dataset.slot===selected)li.setAttribute?.('aria-current','true');
      else li.removeAttribute?.('aria-current');
    }
  }
  function renderInstruction(media=bridge.media()) {
    const header=$('phone-instruction');
    const ready=canMutate()&&!media.reloadRequired;
    if($('phone-shortcuts')) $('phone-shortcuts').hidden=!ready;
    const guide=ready ? bridge.buttonGuide?.(state) : observerGuide();
    renderChoices(guide);
    let instruction;
    if(state&&!simulator&&!connected()) {
      instruction='Нет связи. Проверьте телефон на месте.';
    } else if(state&&!simulator) {
      const health=bridge.health?.(),observation=deviceObservation();
      const usb=health?.phone_connected;
      const checks=[];
      if(health?.audio_input_ready===false) checks.push('микрофон');
      if(health?.audio_output_ready===false || health?.audio?.status==='unavailable') checks.push('динамик');
      if(health?.hid?.physical_ready===false) checks.push('кнопки и трубку');
      if(health?.lighting?.status==='unavailable') checks.push('подсветку');
      instruction=usb==null ? 'Проверяем подключение телефона по USB.' : usb
        ? guide?.heading ? 'Кнопки на телефоне · ' + guide.heading : 'Режим: '+modeLabel(state.session?.node)+'. Управляйте трубкой и кнопками на телефоне.'
        : checks.length ? 'Телефон не готов. Проверьте '+checks.join(', ')+'.'
          : 'Телефон не готов. Проверьте состояние устройств в диагностике.';
      if (!media.inputReady || media.reloadRequired) instruction='Ждём свежих данных с телефона.';
      else if(observation.ordered&&(observation.handset==='unknown'||observation.lightingStatus!=='commanded'))instruction='Телефон пока не готов. Проверьте состояние в диагностике.';
      else if(observation.ordered&&bridge.readiness?.()?.ready!==true)instruction='Сценарий ещё не готов. Дождитесь готовности сервиса.';
      else if (usb && (health.status==='degraded'||health.software_runtime_usable===false||checks.length))
        instruction='Телефон пока не готов. Проверьте состояние в диагностике.';
      else if (usb && ((state.session?.node === 'game_active'
          && state.canonical_state?.mode === 'game_active' && state.canonical_state.game_light_rules === true)
          || (state.transport?.hardware?.acceptance==='physical' && (state.session?.state==='NONE'
              || ['schedule_weather','bear_dialogue','idle','awaiting_handset','profile_ready','session_closed'].includes(state.session?.node))
              && !state.canonical_state?.support_alert)
          || (state.session?.handset_up && state.canonical_state?.ring_phase
              && !['game_active','wellbeing_check'].includes(state.session.node)))) {
        const guide = bridge.interactionGuide(state,media);
        if (guide && guide[2]!=='observer') instruction = guide[0] + '. ' + guide[1];
      }
    } else if(media.reloadRequired) instruction='Сервис перезапущен. Обновите страницу, чтобы продолжить.';
    else if(!simulator) instruction='Подключение к телефону…';
    else if(!connected()) instruction='Соединение с телефоном потеряно';
    else if(!media.inputReady) instruction='Дождитесь актуального состояния телефона.';
    else if(!simulator.admission?.input_ready) instruction='Телефон пока недоступен. Проверьте состояние в инструментах.';
    else if(!simulator.admission.connected) instruction='Устройство ввода отключено';
    else if(guide?.stale) instruction='Подожди, пока обновятся кнопки.';
    else {
      const node=state.session.node;
      const hint=bridge.interactionGuide(state,media);
      const tutorial=node?.startsWith('exhibition_menu_');
      const showHint=node==='awaiting_handset'||node==='session_closed'||(node==='bear_dialogue'&&!media.microphone)
        || (node==='schedule_weather' && state.lighting_effects?.phase==='day_answer')
        || state.session.state==='NONE'
        || Boolean(state.canonical_state?.pending_information_kind || state.canonical_state?.ring_phase)
        || (node==='game_active' && state.canonical_state?.game_light_rules);
      const prompt=showHint ? hint?.[1] : tutorial ? '' : simulator.prompt?.text;
      const title=guide?.heading && Object.keys(guide.labels).length ? guide.heading : '';
      const tutorialHint=(node==='exhibition_menu_repeat_listen'?'Скажите «да» или «нет». ':'')+
        'Выбери нужную кнопку 1–7. Ждать конца подсказки не нужно.';
      instruction=tutorial && (!title || node==='exhibition_menu_repeat_listen') ? tutorialHint :
        prompt || title || hint?.[1] || (bridge.interactionActive(state)?'Выберите кнопку на лапе':'Поднимите трубку');
    }
    if(header.textContent!==instruction)header.textContent=instruction;
  }
  function renderMedia() {
    const media=bridge.media();
    if(state&&!simulator){
      $('phone-mic-indicator').textContent='Микрофон браузера выключен';$('phone-mic-indicator').dataset.live='false';
      $('phone-microphone').disabled=true;$('phone-sound').disabled=true;
      const status='Звук физического телефона — через динамик платы. Экран не включает микрофон браузера.';
      if($('phone-media-status').textContent!==status)$('phone-media-status').textContent=status;
      renderInstruction(media);return;
    }
    const live=media.microphone;
    const label=live?(media.microphoneAccepting?'● Микрофон включён':'Микрофон включён · приём на паузе'):media.pending?'Разрешение микрофона…':'Микрофон выключен';
    $('phone-mic-indicator').textContent=label;$('phone-mic-indicator').dataset.live=String(live);
    const button=$('phone-microphone');button.textContent=live?'Выключить микрофон':media.pending?'Отменить включение':'Включить микрофон';
    button.disabled=!(live||media.pending||canMutate()&&simulator?.microphone?.eligible);
    let status=microphoneError|| (media.audioRetry?(media.audioRetryMessage||'Мишка не расслышал. Попробуй ещё раз.')+' ':'')+(live?(media.microphoneAccepting?'● Мишка слушает через микрофон браузера':'Микрофон включён · Мишка пока не принимает речь'):media.pending?'Разрешите микрофон в запросе браузера':simulator?.microphone?.eligible?'Чтобы говорить, включи микрофон.':media.playing?'Мишка говорит · микрофон выключен':'Микрофон выключен');
    $('phone-media-status').dataset.live=String(live);
    const quiet=state?.canonical_state?.silent_mode===true;
    const enabling=sessionPending?.action==='enable_audio';
    $('phone-sound').textContent=enabling?'Включаем звук…':quiet?'Включить звук сеанса':media.audioReady?'Звук включён':'Включить звук';
    $('phone-sound').disabled=enabling||Boolean(sessionPending)||(quiet&&!bridge.sessionActionIsCurrent(sessionScope('enable_audio')));
    $('phone-sound').setAttribute('aria-pressed',String(media.audioReady&&!quiet));
    const quietDown=quiet&&state.canonical_state.handset==='down'&&!state.session?.handset_up;
    $('phone-sound').hidden=quietDown&&$('phone-sound').disabled&&!enabling;
    button.hidden=quietDown&&button.disabled&&!live&&!media.pending;
    if(quiet && !microphoneError && !live && !media.pending)status=quietDown
      ? 'Тихий режим · управление кнопками'
      : 'Тихий режим. Для озвучивания нажми «Включить звук сеанса». Микрофон не нужен.';
    if(!microphoneError && state?.session?.handset_up && state.canonical_state?.ring_phase)
      status='Трубка поднята. Звонок заканчивается.';
    if($('phone-media-status').textContent!==status)$('phone-media-status').textContent=status;
    renderInstruction(media);
    if(state)bridge.updateGuide(state);
  }
  function diagnostics() {
    const media=bridge.media();
    const pipeline=state?.pipeline_metrics?.pipeline||{};
    const pairs=state&&!simulator?[['Браузер',connected()?'Подключён · наблюдение':'Нет соединения'],['Устройство','Физический телефон'],['Сценарий',state.session?.node||'—'],['Трубка',state.session?.handset_up?'Поднята':'Опущена'],['Аудиовыход','Динамик платы'],['Подсветка','Команды runtime; фактический свет не подтверждён экраном']]:[['Браузер',connected()?'WebSocket подключён':media.authBlocked?'Доступ отклонён':'Соединение потеряно'],['Устройство ввода',simulator?.fault?.input_connected?'Подключено':'Отключено'],['Сеанс',simulator?.session?.state||'Нет данных'],['Сценарий',simulator?.session?.node||'—'],['Профиль',simulator?.profile||'—'],['Идентификация',simulator?.identity_mode||'—'],['Аудиовыход','Web Audio · динамик браузера'],['Маршрут голоса',pipeline.voice_conversion||'Нет данных'],['Резервный маршрут',$('fallback').classList.contains('hidden')?'Нет активного предупреждения':$('fallback').textContent],['Очередь браузера',`${media.queuedPosts} команд · ${media.pendingPCM} PCM`],['Очередь устройства',`${simulator?.fault?.pending_inputs??'—'} / ${simulator?.fault?.max_pending_inputs??'—'}`],['Задержка',`${simulator?.fault?.delay_ms??0} мс`],['Epoch',String(simulator?.epoch??'—')],['Реальное оборудование','Не проверено · виртуальное устройство']];
    $('phone-diagnostics').replaceChildren(...pairs.flatMap(([label,value])=>{const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=label;dd.textContent=value;return[dt,dd];}));
  }
  function renderAvailability(isObserver,live,health) {
    const list=$('phone-availability');
    if(!list||typeof document.createElement!=='function') return;
    const chips=[];
    const observation=deviceObservation();
    const handsetUp=isObserver?(observation.ordered?observation.handset==='up':Boolean(state?.session?.handset_up)):(simulator?.devices?.handset?.state==='up');
    const usbConnected=Boolean(health?.phone_connected);
    if(!live) {
      chips.push(['Нет связи с сервером','bad']);
    } else if(isObserver) {
      chips.push(usbConnected&&(!observation.ordered||observation.handset!=='unknown'&&observation.lightingStatus==='commanded'&&bridge.readiness?.()?.ready===true)?['Управление кнопками и трубкой на телефоне','ok']:
        [health?.phone_connected==null?'Проверяем телефон':'Проверьте устройства телефона','warn']);
      chips.push(['Доступность настроек указана в разделе ниже.','info']);
      if(handsetUp) chips.push(['Усиление микрофона применится после сессии','warn']);
    } else {
      chips.push(canMutate()&&!bridge.media().reloadRequired
        ? ['Трубка и кнопки доступны в браузере','ok']
        : ['Ввод недоступен. Проверьте состояние симулятора.','warn']);
      chips.push(['Громкость и микрофон платы требуют USB-телефон','warn']);
      if(handsetUp) chips.push(['Некоторые настройки применятся после сессии','warn']);
    }
    list.replaceChildren(...chips.map(([text,tone])=>{const li=document.createElement('li');li.textContent=text;li.dataset.tone=tone;return li;}));
  }
  function render() {
    if(document.body)document.body.dataset.panelMode=state&&!simulator?'observer':'simulator';
    const health=typeof bridge.health==='function'?bridge.health():null;
    if(state&&!simulator){
      const live=connected()&&bridge.media().inputReady,physical=state.transport?.hardware?.acceptance==='physical',usbConnected=Boolean(health?.phone_connected);
      const observation=deviceObservation(),handsetUp=Boolean(state.session?.handset_up);
      const observedComponents=!observation.ordered||observation.handset!=='unknown'&&observation.lightingStatus==='commanded';
      const runtimeReady=!observation.ordered||bridge.readiness?.()?.ready===true;
      const available=usbConnected&&observedComponents&&runtimeReady;
      $('phone-connection').dataset.live=String(live&&available);
      $('phone-connection').dataset.state=!live?'offline':available?'active':'disconnected';
      $('phone-connection').textContent=!live?(connected()?'Синхронизация…':'Нет связи'):health?.phone_connected==null?'Ожидаем состояние USB':available?'Телефон подключён':usbConnected&&observedComponents&&!runtimeReady?'Сценарий ещё не готов':'Телефон не готов';
      const finishing=handsetUp && (state.canonical_state?.ring_phase==='finishing'
        || (state.canonical_state?.ring_phase==='joining' && state.session?.node==='awaiting_handset'));
      if($('phone-mode-badge')) $('phone-mode-badge').textContent=live
        ? finishing?'Звонок заканчивается':'Режим: '+modeLabel(state.session?.node) : 'Режим неизвестен';
      if($('phone-handset-badge')) $('phone-handset-badge').textContent=!live||(observation.ordered?observation.handset==='unknown':state.session?.handset_up==null)?'Трубка: нет данных':(observation.ordered?observation.handset==='up':handsetUp)?'Трубка поднята':'Трубка положена';
      if($('phone-open-tools')) $('phone-open-tools').textContent='Диагностика';
      renderAvailability(true,live,health);
      $('phone-context').textContent=!live?'Ожидаем новые данные от телефона.':physical && health?.phone_connected==null
        ? 'Физический телефон · звук через динамик платы. Статус USB ещё не получен.'
        : physical?(available?'':'Не все устройства телефона готовы'):'Управление с этого экрана недоступно';
      $('phone-tools-intro').textContent='Наблюдение за физическим устройством. Виртуальные кнопки, RFID и журнал симулятора здесь недоступны.';
      $('phone-render-notice').textContent=observation.ordered&&observation.lightingStatus==='write_fault'?'Ошибка записи подсветки. Фактический свет неизвестен.':observation.ordered&&observation.lightingStatus==='checking'?'Подсветка: проверка подключения.':observation.ordered&&observation.lightingStatus==='unavailable'?'Подсветка: нет свежих данных.':'Показаны команды подсветки. Фактический свет и слышимость проверяются на устройстве.';
      for(const button of Object.values(sessionButtons))if(button){button.hidden=true;button.disabled=true;}
      for(const id of ['phone-handset','phone-reset','reset','phone-microphone','phone-sound','phone-input-disconnect','phone-input-reconnect','phone-text','phone-wav','phone-refresh-journal'])if($(id))$(id).disabled=true;
      $('phone-prompt').textContent=!live?'Нет свежих данных.':finishing?'Трубка поднята. Звонок заканчивается.':'Текст личных ответов скрыт. Режим: '+modeLabel(state.session?.node);
      renderMechanical();renderMedia();if(tools.open)diagnostics();return;
    }
    const isSim=Boolean(simulator)||state?.hardware_mode==='simulator';
    $('phone-context').textContent=isSim?'РЕЖИМ СИМУЛЯТОРА (не физический телефон) · звук через браузер':'Физический телефон · наблюдение';
    $('phone-tools-intro').textContent=isSim?'РЕЖИМ СИМУЛЯТОРА: виртуальное устройство использует тот же сценарий Мишки.':'Физический телефон работает через USB.';
    const live=connected(),up=simulator?.devices?.handset?.state==='up';
    const media=bridge.media();
    const admitted=simulator?.admission?.input_ready;
    $('phone-connection').dataset.live=String(live&&admitted&&media.inputReady);
    $('phone-connection').dataset.state=!live?'offline':(admitted&&media.inputReady&&simulator?.admission?.connected)?'active':'disconnected';
    $('phone-connection').textContent=media.authBlocked?'Доступ отклонён · обновите страницу':media.reloadRequired?'Сервис перезапущен · обновите страницу':!live?'Нет связи · переподключение…':!media.inputReady||!simulator?'Ожидание актуального состояния…':!admitted?'Сценарий ещё не готов':!simulator.admission.connected?'Виртуальный ввод отключён':'Симулятор подключён';
    const current=live&&media.inputReady&&simulator&&!media.reloadRequired;
    const finishing=up && (state?.canonical_state?.ring_phase==='finishing'
      || (state?.canonical_state?.ring_phase==='joining' && (simulator?.session?.node||state?.session?.node)==='awaiting_handset'));
    if($('phone-mode-badge')) $('phone-mode-badge').textContent=current?finishing?'Звонок заканчивается':'Режим: '+modeLabel(simulator?.session?.node||state?.session?.node):'Режим неизвестен';
    if($('phone-handset-badge')) $('phone-handset-badge').textContent=!current||!simulator.devices?.handset?.state?'Трубка: нет данных':up?'Трубка поднята':'Трубка положена';
    if($('phone-open-tools')) $('phone-open-tools').textContent='Инструменты';
    renderAvailability(false,live,health);
    $('phone-context').textContent=simulator?.devices?.rfid?.synthetic
      ?'РЕЖИМ СИМУЛЯТОРА (не физический телефон) · синтетическое RFID · звук через браузер'
      :'РЕЖИМ СИМУЛЯТОРА (не физический телефон) · звук через браузер';
    const handsetLabel=up?'Положить трубку':'Поднять трубку';
    $('phone-handset').textContent=handsetPending==='up'?'Положить трубку':handsetPending==='down'?'Ожидание телефона…':handsetLabel;
    $('phone-handset').disabled=handsetPending==='down'||!simulator||(!up&&handsetPending!=='up'&&!canMutate());
    const actions=Array.isArray(simulator?.session?.session_actions)?simulator.session.session_actions:[];
    for(const [action,button] of Object.entries(sessionButtons))if(button){
      const pending=sessionPending?.action===action;
      const available=actions.includes(action)||(action==='end'&&['start','end','enable_audio'].includes(sessionPending?.action));
      button.hidden=!available;
      button.disabled=!available||pending||(action!=='end'&&Boolean(sessionPending))||!bridge.sessionActionIsCurrent(sessionScope(action));
      button.textContent=pending?{start:'Начинаем…',end:'Завершаем…',skip_interview:'Переходим к занятиям…'}[action]:{start:'Начать',end:'Завершить',skip_interview:'Сразу к занятиям'}[action];
    }
    const dayAnswer=up && state?.session?.node==='schedule_weather' && state.canonical_state?.mode==='schedule_weather'
      && state.lighting_effects?.phase==='day_answer';
    $('phone-prompt').textContent=!current?'Нет свежих данных.':finishing?'Трубка поднята. Звонок заканчивается.':
      dayAnswer?'Мой день. Текст личных ответов скрыт.':simulator?.prompt?.text||'Сейчас нет записанной реплики. Текст личных ответов скрыт.';
    const rfidReady=canMutate()&&Boolean(simulator?.devices?.rfid?.available);
    for(const button of document.querySelectorAll('[data-phone-card]'))button.disabled=!rfidReady;
    if(!rfidReady&&$('phone-rfid-result').textContent==='Карта не предъявлена'){
      $('phone-rfid-result').textContent=!connected()?'Нет соединения с телефоном':!simulator?.devices?.rfid?.available?'Синтетический RFID недоступен':'Дождитесь готовности устройства';
    } else if(rfidReady&&['Нет соединения с телефоном','Синтетический RFID недоступен','Дождитесь готовности устройства'].includes($('phone-rfid-result').textContent)){
      $('phone-rfid-result').textContent='Карта не предъявлена';
    }
    $('phone-reset').disabled=!simulator||bridge.media().authBlocked;
    $('phone-input-disconnect').disabled=!connected()||!simulator?.fault?.input_connected;
    $('phone-input-reconnect').disabled=!connected()||simulator?.fault?.input_connected;
    $('phone-text').disabled=!canMutate();$('phone-wav').disabled=!canMutate();
    renderMechanical();renderMedia();if(tools.open)diagnostics();
  }
  function update(value) {
    if(!value?.simulator){
      if(!value?.session||!bridge.acceptSnapshot(value,state))return;
      if(!state||simulator){cleanup();rendererGeneration++;model?.destroy();model=null;stage.dataset.renderer=$('clinic-camera')?'fixed':'observer';for(const key of keys.values())for(const property of ['left','top','width','height'])key.style.removeProperty(property);}
      state=value;simulator=null;render();return;
    }
    if(!bridge.acceptSnapshot(value,state))return;
    const next=value.simulator;
    // console.render already revoked old media before accepting the new owner.
    if((lastEpoch!==null&&next.epoch!==lastEpoch)||(state?.simulator?.session?.session_id!==undefined
      &&next.session.session_id!==state.simulator.session.session_id))cleanup({preserveMedia:true});
    lastEpoch=next.epoch;state=value;simulator=next;
    render();
    if(tools.open)refreshJournal();
  }
  async function refreshJournal() {
    if(journalInFlight||!connected()||!simulator)return;
    journalInFlight=true;
    try {
      const controller=new AbortController();const timer=window.setTimeout(()=>controller.abort(),7000);
      let response;try{response=await fetch(`/stand/simulator/journal?after=${journalCursor}`,{cache:'no-store',signal:controller.signal});}finally{clearTimeout(timer);}
      if(!response.ok)throw new Error(`Журнал: HTTP ${response.status}`);
      const journal=await response.json();
      journalCursor=journal.cursor;
      if(journal.gap)journalItems=[];
      journalItems.push(...journal.items);journalItems=journalItems.slice(-90);
      $('phone-journal-status').textContent=`${journalCursor} событий${journal.gap?' · ранние записи вытеснены':''}`;
      $('phone-journal').replaceChildren(...journalItems.slice().reverse().map(item=>{const li=document.createElement('li');li.textContent=`#${item.cursor} ${item.kind||''} ${item.type||item.name||''} ${JSON.stringify(item.data||item.payload||{})}`;return li;}));
    } catch(error){$('phone-journal-status').textContent=error.message;}
    finally{journalInFlight=false;}
  }
  function openTools() {drawerReturn=document.activeElement;tools.showModal();diagnostics();refreshJournal();}
  function closeTools() {tools.close();drawerReturn?.focus();}
  $('phone-open-tools').onclick=openTools;$('phone-close-tools').onclick=closeTools;
  tools.addEventListener('close',()=>drawerReturn?.focus());
  tools.addEventListener('click',event=>{if(event.target===tools){const r=tools.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right)closeTools();}});
  tools.addEventListener('cancel',()=>input.cancel());
  $('phone-handset').onclick=handset;
  $('phone-reset').onclick=reset;$('reset').onclick=reset;
  $('handset-up').onclick=()=>send({action:'handset',state:'up'}).catch(showError);
  $('handset-down').onclick=()=>{cleanup();send({action:'handset',state:'down'}).catch(showError);};
  let soundActivation=null;
  const soundScope=()=>({body:simulator?.session?.session_actions?.includes('enable_audio')?sessionScope('enable_audio'):null,connection:bridge.media().connection});
  async function enableSound(captured=soundScope()){
    if(state&&!simulator)return;
    if(captured.cancelled||captured.connection!==bridge.media().connection)return;
    if(captured.body)return sessionAction('enable_audio',captured.body,captured.connection);
    try{await bridge.unlockAudio();renderMedia();}catch(error){showError(error);}
  }
  $('phone-sound').onpointerdown=event=>{if(event.button===0)soundActivation=soundScope();};
  $('phone-sound').onkeydown=event=>{if(['Space','Enter'].includes(event.code)){if(event.repeat)event.preventDefault();else soundActivation=soundScope();}};
  $('phone-sound').onpointercancel=$('phone-sound').onblur=()=>{if(soundActivation)soundActivation.cancelled=true;};
  $('phone-sound').onclick=event=>{const captured=soundActivation;soundActivation=null;if(captured?.cancelled||(event?.detail>0&&!captured))return;return enableSound(captured||soundScope());};
  window.mishkaPhoneEnableAudio=()=>enableSound();
  $('phone-microphone').onclick=async()=>{
    microphoneError='';
    try{if(bridge.media().microphone||bridge.media().pending){bridge.stopMic();renderMedia();return;}const promise=bridge.startMic();renderMedia();await promise;}
    catch(error){microphoneError=error.name==='NotAllowedError'?'Доступ к микрофону запрещён. Разрешите его в настройках браузера и повторите.':error.message;}
    renderMedia();
  };
  for(const [action,button] of Object.entries(sessionButtons))if(button){
    let activation=null;
    button.onpointerdown=event=>{if(event.button===0)activation={body:sessionScope(action)};};
    button.onkeydown=event=>{if(['Space','Enter'].includes(event.code)){if(event.repeat)event.preventDefault();else activation={body:sessionScope(action)};}};
    button.onpointercancel=button.onblur=()=>{if(activation)activation.cancelled=true;};
    button.onclick=event=>{
      const captured=activation;activation=null;
      if(button.hidden||button.disabled||captured?.cancelled||(event.detail>0&&!captured))return;
      return sessionAction(action,captured?.body||sessionScope(action));
    };
  }
  for(const [id,key] of keys) {
    key.addEventListener('pointerdown',event=>{if(event.button!==0)return;event.preventDefault();if(input.press(id,event.pointerId)){pointers.set(event.pointerId,id);key.setPointerCapture(event.pointerId);}});
    key.addEventListener('pointerup',event=>{event.preventDefault();pointers.delete(event.pointerId);input.release(id,false,event.pointerId);});
    key.addEventListener('pointercancel',event=>{pointers.delete(event.pointerId);input.release(id,true,event.pointerId);});
    key.addEventListener('lostpointercapture',event=>{pointers.delete(event.pointerId);input.release(id,true,event.pointerId);});
    key.addEventListener('keydown',event=>{if(['Space','Enter'].includes(event.code)){event.preventDefault();if(!event.repeat)input.press(id,event.code);}});
    key.addEventListener('keyup',event=>{if(['Space','Enter'].includes(event.code)){event.preventDefault();input.release(id,false,event.code);}});
    key.addEventListener('blur',()=>input.release(id,true));
    key.addEventListener('click',event=>{event.preventDefault();if(event.detail===0&&!input.active.has(id)){input.press(id);input.release(id);}});
  }
  window.addEventListener('pointerup',event=>{const id=pointers.get(event.pointerId);pointers.delete(event.pointerId);if(id)input.release(id,false,event.pointerId);});
  window.addEventListener('pointercancel',event=>{const id=pointers.get(event.pointerId);pointers.delete(event.pointerId);if(id)input.release(id,true,event.pointerId);});
  window.addEventListener('keydown',event=>{
    if(event.defaultPrevented||event.repeat||tools.open||['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName)||document.activeElement?.isContentEditable)return;
    const id=Number(event.key);
    if(keys.has(id)){event.preventDefault();input.press(id,event.code);}
    else if(event.code==='Space'&&!['BUTTON','SUMMARY','A'].includes(document.activeElement?.tagName)){event.preventDefault();handset();}
  });
  window.addEventListener('keyup',event=>{const id=Number(event.key);if(input.active.has(id)){event.preventDefault();input.release(id,false,event.code);}});
  window.addEventListener('blur',()=>input.cancel());
  document.addEventListener('visibilitychange',()=>{if(document.hidden){cleanup();clearTimeout(mediaTimer);}else if(!stopped)tickMedia();});
  window.addEventListener('pagehide',()=>{stopped=true;cleanup();clearTimeout(mediaTimer);rendererGeneration++;model?.destroy();model=null;});
  window.addEventListener('pageshow',event=>{if(!event.persisted)return;stopped=false;tickMedia();if(!model)threeView();render();});
  for(const button of document.querySelectorAll('[data-phone-card]'))button.onclick=async()=>{
    const card=button.dataset.phoneCard;
    $('phone-rfid-result').textContent=`Чтение ${card} через Max…`;
    try{
      const value=await send({action:'rfid',card});
      if(!value){$('phone-rfid-result').textContent='Операция отменена';return;}
      const status=value.result?.auth_status;
      const messages={
        identified:`Карта ${card}: авторизация принята`,
        no_personalization:`Карта ${card}: профиль не найден или в архиве (гость)`,
        ignored_in_current_state:`Карта ${card}: не применена в текущем состоянии сеанса`,
        duplicate_suppressed:`Карта ${card}: повторное чтение подавлено Max`,
      };
      $('phone-rfid-result').textContent=messages[status]||`Max: ${value.result?.reason||'чтение завершено'}`;
    }
    catch(error){$('phone-rfid-result').textContent=error.message;showError(error);}
  };
  const fault=async body=>{if(body.mode==='disconnect')cleanup();try{await send({device:'input',...body},'/stand/simulator/fault');}catch(error){showError(error);}};
  $('phone-input-disconnect').onclick=()=>fault({mode:'disconnect'});
  $('phone-input-reconnect').onclick=()=>fault({mode:'reconnect'});
  $('phone-delay-form').onsubmit=event=>{event.preventDefault();fault({mode:'delay',delay_ms:Number($('phone-delay').value)});};
  $('phone-text-form').onsubmit=async event=>{event.preventDefault();const text=$('phone-text').value.trim();if(!text||!canMutate())return;bridge.clearMic();try{await bridge.post('/stand/text',{text});$('phone-text').value='';}catch(error){showError(error);}};
  $('phone-wav').onchange=event=>{bridge.clearMic();$('wav').onchange(event).catch(showError);};
  $('phone-refresh-journal').onclick=refreshJournal;
  function flatView(message,generation) {
    if(generation!==rendererGeneration||stopped)return;
    rendererGeneration++;
    const failed=model;model=null;
    failed?.destroy();
    stage.dataset.renderer=$('clinic-camera')?'fixed':'flat';
    for(const key of keys.values())for(const property of ['left','top','width','height'])key.style.removeProperty(property);
    $('phone-render-notice').textContent=message;
    renderMechanical();
  }
  async function threeView() {
    const generation=++rendererGeneration;
    try {
      if($('clinic-camera')){stage.dataset.renderer='fixed';return;}if(state&&!simulator)return;
      const {createPhoneModel}=await import('./phone-model.js?v=3-fill-channel-fix');
      if(generation!==rendererGeneration||stopped)return;
      model=createPhoneModel(stage,{press:id=>input.press(id,'model'),release:(id,cancel)=>input.release(id,cancel,'model'),handset,project:(id,x,y,w,ratio)=>{const key=keys.get(id);key.style.left=`${x*100}%`;key.style.top=`${y*100}%`;key.style.width=`${w*stage.clientWidth}px`;key.style.height=`${w*stage.clientWidth*ratio}px`;},onFailure:message=>flatView(message,generation)});
      stage.dataset.renderer='three';model.update(simulator,input.pressed());$('phone-render-notice').textContent='';
    } catch(error){flatView('3D недоступен: включено плоское управление.',generation);}
  }
  window.mishkaPhoneObserverBoundary=()=>{if(!simulator){state=null;renderMechanical()}};
  window.mishkaPhoneUpdate=update;
  window.mishkaPhoneError=showError;
  window.mishkaPhoneMedia=renderMedia;
  window.mishkaPhoneHealth=()=>{if(state&&!simulator&&!stopped)render();};
  window.mishkaPhoneConnection=live=>{if(!live)cleanup({preserveReconnect:true});render();};
  function tickMedia() {clearTimeout(mediaTimer);if(stopped||document.hidden)return;renderMedia();mediaTimer=setTimeout(tickMedia,350);}
  if(bridge.snapshot())update(bridge.snapshot());else render();
  tickMedia();threeView();
}
mountPhone();
