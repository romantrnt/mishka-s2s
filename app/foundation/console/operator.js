(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const events = {
    AnonymousStart:'Гостевой вход',SessionStarted:'Сеанс начат',SessionAudioEnabled:'Звук разрешён',
    InterviewSkipped:'Знакомство пропущено',SessionReset:'Сеанс сброшен',SessionCancel:'Сеанс завершён',
    InteractionIdleExpired:'Таймер бездействия',HandsetLifted:'Трубка поднята',HandsetPlaced:'Трубка положена',
    ButtonPressed:'Нажата кнопка',ButtonReleased:'Кнопка отпущена',ButtonHeld:'Удержание кнопки',ButtonLongHeld:'Долгое удержание',
    SpeechReceived:'Обнаружена речь',VoiceIntentReady:'Голосовая команда обработана',
    AudioStarted:'Воспроизведение началось',AudioCompleted:'Воспроизведение завершилось',AudioFailed:'Ошибка воспроизведения',
    DialogueFallback:'Резервный ответ',TimeoutFired:'Сработал таймер',WelcomeTimerFired:'Окончилось ожидание приветствия',
    GameTimer:'Шаг игрового таймера',HardwareDisconnected:'Устройство отключено',HardwareReconnected:'Устройство подключено',
    ExhibitionOnboardingComplete:'Знакомство завершено',ExhibitionMenuWaveComplete:'Подсказка меню завершена',StoryChoiceWaveComplete:'Выбор сказки готов',
    ClientProfileReady:'Авторизация готова',ClientProfileCleared:'Авторизация очищена',IdentityReadyExpired:'Ожидание авторизации истекло',IdentityAuthorizationExpired:'Авторизация истекла',
  };
  const modes = {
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
  const statuses = {
    ready:'Готов',degraded:'Требует внимания',available:'Доступно',unavailable:'Недоступно',simulated:'Симулятор',
    active:'Работает',stopped:'Остановлено',not_started:'Не запущено',device_unavailable:'Устройство недоступно',
    device_disconnected:'Устройство отключено',input_desynchronized:'Нарушена синхронизация',reader_exception:'Ошибка чтения',dispatch_failure:'Ошибка обработки',
    up:'Поднята',down:'Положена',BOOTING:'Запуск',WARMING_UP:'Прогрев',READY:'Готов',DEGRADED:'Требует внимания',STOPPING:'Остановка',
  };
  const components = {
    hid_start:'Запуск кнопок и трубки',hid_reader:'Кнопки и трубка',physical_lighting_loss:'Подсветка',story_playback:'Воспроизведение сказки',
    device_command:'Команда устройству',panel_session:'Управление сеансом',uart_ingress:'Ввод UART',uart_egress:'Вывод UART',
    raw_uart:'Транспорт UART',phrase_audio:'Звук реплики',story_audio:'Звук сказки',shutdown:'Завершение работы',
    headless_audio:'Звук телефона',headless_audio_capture:'Микрофон телефона',headless_audio_processing:'Обработка звука',
  };
  const label = (map, key, fallback='Неизвестно') => Object.hasOwn(map, key) ? map[key] : fallback;
  const localClock = new Intl.DateTimeFormat('ru-RU', {
    timeZone:'Europe/Moscow', hour:'2-digit',minute:'2-digit',second:'2-digit'
  });
  const clock = value => localClock.format(new Date(value * 1000));
  let cursor=0,stream='',items=[],stopped=false,healthSignature=null;
  const statusPoll={timer:null,request:null,waitRevision:null},journalPoll={timer:null,request:null};
  let significantSignature=null,journalSignature='',journalVisit='',journalEventsSignature='',journalNameRenderKey='',journalFilter='all',lastSampledAt=null;
  const journalRows=new Map();
  const journalKinds=new Set(['input','decision','output','playback','game','lifecycle','error']);
  const outputStates={planned:'Запланировано',queued:'В очереди',dispatch_started:'Начата передача на воспроизведение',started:'Началось',completed:'Завершилось',cancelled:'Отменено',failed:'Ошибка'};
  const playbackStates={queued:'Воспроизведение в очереди',dispatch_started:'Начата передача звука на воспроизведение',started:'Воспроизведение началось',completed:'Воспроизведение завершилось',cancelled:'Воспроизведение отменено',failed:'Ошибка воспроизведения'};
  const gamePhases={started:'Игра началась',question:'Вопрос игры',answer:'Ответ в игре',result:'Результат игры',hint:'Подсказка игры',round:'Раунд игры',completed:'Игра завершилась',cancelled:'Игра отменена'};
  const gameResults={correct:'Верно',incorrect:'Неверно',accepted:'Ответ принят',rejected:'Ответ не принят',unknown:'Результат неизвестен',skipped:'Пропущено'};
  const journalSources={voice:'Микрофон',text:'Текстовый ввод',button:'Кнопка',handset:'Трубка',recorded:'Готовая запись',generated:'Сгенерированный ответ',authored:'Авторская сказка',dialogue:'Разговор',operator:'Оператор голосом Мишки'};
  const journalErrors={stt_failure:'Не удалось распознать речь',stt_busy:'Распознавание речи занято',vad_failure:'Не удалось обработать речевой фрагмент',audio_too_long:'Речевой фрагмент слишком длинный',audio_failed:'Ошибка воспроизведения',response_audio_failed:'Не удалось озвучить ответ',provider_or_validation_failure:'Ответ не подготовлен или не прошёл проверку'};
  const journalStages={vad:'Выделение речи',stt:'Распознавание речи',playback:'Воспроизведение звука',audio_pipeline:'Подготовка звука',dialogue_response:'Подготовка ответа Мишки',storage:'Локальная запись журнала'};
  const journalReactions={retry_input:'Ожидается повторный ввод',canonical_recovery:'Восстановление по правилам текущего сценария',safe_fallback:'Безопасный резервный ответ'};
  const significantReasons = {
    urgent_safety: {level:'urgent', badge:'Срочный сигнал', reason:'Сигнал безопасности'},
    help_requested: {level:'urgent', badge:'Срочный сигнал', reason:'Запрошена помощь взрослого'},
    concern_dialogue_empathy: {level:'notice', badge:'Обращение', reason:'Жалоба или дискомфорт · без блокировки'},
    ambiguous_pain_clarify: {level:'notice', badge:'Обращение', reason:'Упоминание боли · Мишка уточняет самочувствие'},
    ambiguous_fear_clarify: {level:'notice', badge:'Обращение', reason:'Упоминание страха · Мишка уточняет самочувствие'},
    procedure_pain_question: {level:'notice', badge:'Обращение', reason:'Вопрос о процедуре · без блокировки'},
    procedure_pain_ambiguous: {level:'notice', badge:'Обращение', reason:'Вопрос о процедуре · без блокировки'},
    concern_guidance: {level:'notice', badge:'Обращение', reason:'Обращение в разделе поддержки'},
    help_conversation: {level:'notice', badge:'Обращение', reason:'Ребёнок заговорил в разделе помощи'},
    support_response: {level:'notice', badge:'Обращение', reason:'Обращение в разделе поддержки'},
    mood_report: {level:'notice', badge:'Обращение', reason:'Ответ о настроении'},
  };
  const idleModes = new Set(['idle','session_closed','awaiting_handset','profile_ready','unknown']);
  const setText=(id,value)=>{const el=$(id);if(el&&el.textContent!==value) el.textContent=value;};
  // Locale translation may change the displayed string. Compare the last
  // source value, not translated DOM text, to avoid repeatedly reannouncing
  // the same urgent alert or replacing it while faster status polls arrive.
  const statusCopies=new WeakMap();
  const statusText=(id,value)=>{const el=$(id);if(!el||statusCopies.get(el)===value)return;
    statusCopies.set(el,value);if(el.textContent!==value)el.textContent=value;};
  const makeBadge=(text,tone)=>{const b=document.createElement('span');b.className='badge';if(tone)b.dataset.tone=tone;b.textContent=text;return b;};

  function clearJournal() {
    if($('operator-journal-feed')){ $('operator-journal-feed')._clinicVisit=null; $('operator-journal-feed').dataset.journalMode=''; $('operator-journal-feed')._addressing=null; $('operator-journal-feed').replaceChildren(); }
    $('operator-significant-list')?.replaceChildren();
    if($('operator-significant-panel')) $('operator-significant-panel').dataset.empty='true';
    setText('operator-significant-count','0');
    if($('operator-significant-empty')) $('operator-significant-empty').hidden=false;
    if($('operator-journal-content')) $('operator-journal-content').hidden=true;
    if($('operator-journal-latest')) $('operator-journal-latest').hidden=true;
    setText('operator-journal-count','');
    journalRows.clear();significantSignature=null;
    journalSignature='';journalVisit='';journalEventsSignature='';journalNameRenderKey='';
  }

  function extractSignificant(ordered) {
    const bySequence=new Map();
    const list=[];
    for(let i=0;i<ordered.length;i++) {
      const item=ordered[i];
      if(item.kind!=='input'||!['voice','text'].includes(item.source)||typeof item.text!=='string'||!item.text.trim()) continue;
      let match=null;
      for(let j=i+1;j<ordered.length;j++) {
        const next=ordered[j];
        // A later device action cannot make an earlier quote significant.
        if(next.kind==='input'||next.kind==='lifecycle') break;
        if(next.kind==='decision') {
          if(!['SpeechReceived','VoiceIntentReady'].includes(next.action)||next.accepted!==true) break;
          if(next.reason&&Object.hasOwn(significantReasons,next.reason)) {match=significantReasons[next.reason];break;}
          if(next.to_mode==='safety_stop'&&next.accepted===true) match=significantReasons.urgent_safety;
          break;
        }
      }
      if(match) {
        const entry={sequence:item.sequence,at:item.at,text:item.text,source:item.source,...match};
        bySequence.set(item.sequence,entry);
        list.push(entry);
      }
    }
    return {bySequence,list};
  }

  // An accepted engine event means the handler consumed it, not that a
  // name was recognized/confirmed. Project only committed, fixed outcomes.
  const nameOutcomeTitles={
    exhibition_name_unrecognized:['Имя не определено','Name could not be determined','未能确定姓名'],
    exhibition_name_fragment_clarification:['Нужно уточнить имя','Name needs clarification','需要澄清姓名'],
    exhibition_name_confirmation_started:['Имя требует подтверждения','Name needs confirmation','需要确认姓名'],
    exhibition_name_confirmation_unrecognized:['Ответ на подтверждение имени не определён','Confirmation answer unclear','姓名确认回答不明确'],
    exhibition_name_correction_requested:['Имя не подтверждено; нужен повтор','Name not confirmed; try again','姓名未确认，需要重试'],
    exhibition_name_confirmation_waiting:['Ожидается вопрос-подтверждение имени','Waiting for the name confirmation prompt','等待姓名确认提示'],
  };
  const journalLocale=()=>({ru:0,en:1,zh:2})[document.documentElement?.lang]??0;
  function nameDecisionTitle(item,confirmed,locale=journalLocale()){
    if(item.kind!=='decision')return null;
    if(confirmed&&item.accepted===true) return (item.reason==='exhibition_name_corrected'?
      ['Имя изменено','Name corrected','姓名已更正']:['Имя принято','Name accepted','姓名已接受'])[locale];
    if(item.action!=='SpeechReceived')return null;
    if(item.accepted===true&&Object.hasOwn(nameOutcomeTitles,item.reason))return nameOutcomeTitles[item.reason][locale];
    if(item.accepted===false&&item.code==='stt_low_confidence'&&
       ['exhibition_name_question','exhibition_name_capture'].includes(item.from_mode))
      return ['ASR: недостаточная уверенность','ASR: confidence too low','语音识别置信度过低'][locale];
    return null;
  }
  function acceptedNameDecisions(data,visit,ordered){
    const a=data.addressing,byId=new Map(ordered.map(e=>[e.sequence,e]));
    // Do not infer identity from a transcript, ASR score, or age transition.
    // Only the existing same-visit authorized acceptance receipt suffices.
    return new Set((a&&visit&&a.visit_id===visit&&Array.isArray(a.changes)?a.changes:[]).slice(0,2048)
      .filter(v=>{const e=byId.get(v?.after);return typeof v?.name==='string'&&v.name.length<=64&&
        /^[\p{L}][\p{L} ’'-]*$/u.test(v.name)&&e?.kind==='decision'&&e.accepted===true&&
        ['exhibition_age_question_started','exhibition_name_corrected'].includes(e.reason);})
      .map(v=>v.after));
  }
  function feedCategory(item, sig, confirmed=false) {
    if(sig) return 'significant';
    if(nameDecisionTitle(item,confirmed))return 'speech';
    if(item.kind==='input'&&['voice','text'].includes(item.source)) return 'speech';
    if(item.kind==='output') return (item.source==='authored'||item.source==='recorded')?'activities':'speech';
    if(item.kind==='game') return 'activities';
    if(item.kind==='decision'&&['game_menu','game_active','fixed_story_menu','fixed_story_playing','personal_story_theme','personal_story_generating','personal_story_playing'].includes(item.to_mode)) return 'activities';
    return 'events';
  }

  function matchesJournalFilter(li) {
    if(journalFilter==='all') return true;
    if(journalFilter==='significant') return li.dataset.significant==='true';
    if(journalFilter==='speech') return li.dataset.category==='speech'||li.dataset.category==='significant';
    return li.dataset.category===journalFilter;
  }

  function applyJournalFilter() {
    const feed=$('operator-journal-feed');
    if(!feed) return;
    for(const li of feed.children) li.hidden=!matchesJournalFilter(li);
  }

  function updateRowSignificance(li, sig) {
    const slot=li._sigSlot;
    if(!slot) return;
    const prev=li._clinicSignal;
    if(prev===null&&!sig||prev&&sig&&prev.level===sig.level&&prev.badge===sig.badge&&prev.reason===sig.reason)return;
    li._clinicSignal=sig?{level:sig.level,badge:sig.badge,reason:sig.reason}:null;
    if(sig) {
      li.dataset.significance=sig.level;
      li.dataset.significant='true';
      slot.hidden=false;
      slot.replaceChildren(makeBadge(sig.badge,sig.level),' ',sig.reason);
    } else {
      delete li.dataset.significance;
      li.dataset.significant='false';
      slot.hidden=true;
      slot.replaceChildren();
    }
  }

  function journalRow(item, sig, confirmed=false) {
    const nameTitle=nameDecisionTitle(item,confirmed);
    // A timer reaching its deadline is not a session ending. Only a
    // committed decision carries the outcome; the raw monitor event does not.
    const committedIdle=item.kind==='decision'&&item.action==='InteractionIdleExpired'&&item.accepted===true;
    const returnedToMenu=committedIdle&&item.reason==='dialogue_idle_menu';
    const idleTitle=returnedToMenu?'Возврат в главное меню после минуты тишины':
      committedIdle&&item.reason==='interaction_idle'?'Сеанс завершён по бездействию':null;
    const li=document.createElement('li'),time=document.createElement('time'),body=document.createElement('div');
    const stamp=new Date(item.at);time.textContent=localClock.format(stamp);time.dateTime=stamp.toISOString();
    const head=document.createElement('div');head.className='operator-row-head';
    const title=document.createElement('span');title.className='operator-row-title';
    const sigSlot=document.createElement('div');sigSlot.className='operator-row-detail';sigSlot.hidden=true;
    li._sigSlot=sigSlot;
    const fields=document.createElement('dl');fields.className='operator-journal-fields';
    const field=(name,value)=>{if(value===undefined||value===null||value==='') return;const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=name;dd.textContent=String(value);fields.append(dt,dd);};
    let sourceBadge=null,quoteText='';
    if(item.kind==='input') {
      if(item.source==='voice'||item.source==='text') {
        sourceBadge=makeBadge('Ребёнок','child');
        title.textContent=item.source==='voice'?(item.recognized===false?'Речь не разобрана':'Распознано ASR · возможны ошибки'):'Текстовый ввод';
        if(typeof item.text==='string'&&item.text.trim()) quoteText=item.text;
        if(Number.isFinite(item.confidence)) field('Оценка ASR',item.confidence);
      } else {
        sourceBadge=makeBadge('Событие','event');
        title.textContent=label(journalSources,item.source,'Ввод устройства');
        if(item.source==='button') {field('Кнопка',item.button_id);field('Действие',label({pressed:'Нажата',released:'Отпущена',hold:'Удержание'},item.edge));}
        if(item.source==='handset') field('Положение',label(statuses,item.handset));
      }
    } else if(item.kind==='decision') {
      sourceBadge=makeBadge('Событие','event');
      title.textContent=nameTitle||idleTitle||(item.accepted===true?'Действие принято':item.accepted===false?'Действие не принято':'Решение системы');
      if(item.from_mode||item.to_mode) field('Переход',`${label(modes,item.from_mode,item.from_mode||'Неизвестно')} → ${label(modes,item.to_mode,item.to_mode||'Неизвестно')}`);
      field('Действие',label(events,item.action,item.action));field('Причина',item.reason);field('Код',item.code);
    } else if(item.kind==='output') {
      sourceBadge=makeBadge(item.source==='operator'?'Оператор голосом Мишки':'Мишка','mishka');
      title.textContent='Ответ Мишки';
      if(typeof item.text==='string'&&item.text.trim()) quoteText=item.text;
      field('Этап',item.state?label(outputStates,item.state):undefined);
      field('Источник',label(journalSources,item.source));
    } else if(item.kind==='playback') {
      sourceBadge=makeBadge('Событие','event');
      title.textContent=label(playbackStates,item.state,'Событие воспроизведения');
      if(Number.isFinite(item.duration_ms)) field('Длительность, мс',item.duration_ms);
    } else if(item.kind==='game') {
      sourceBadge=makeBadge('Игра','game');
      title.textContent=label(gamePhases,item.phase,'Событие игры');
      field('Игра',item.game_name||item.game_id);field('Раунд',item.round);
      field('Вопрос',item.question);field('Ответ',item.answer);field('Подсказка',item.hint);field('Событие',item.text);
      if(item.result) field('Результат',label(gameResults,item.result));
    } else if(item.kind==='lifecycle') {
      sourceBadge=makeBadge('Событие','event');
      title.textContent=label({started:'Сеанс начат',ended:'Сеанс завершён',reset:'Сеанс сброшен'},item.state,'Событие сеанса');
    } else {
      sourceBadge=makeBadge('Ошибка','urgent');
      title.textContent=label(journalErrors,item.code,'Ошибка: причина не уточнена');li.dataset.level='error';
      field('Этап',label(journalStages,item.stage,'Этап не определён'));field('Реакция системы',label(journalReactions,item.reaction,'Реакция не уточнена'));field('Код',item.code);
      if(item.stage&&!Object.hasOwn(journalStages,item.stage)) field('Технический этап',item.stage);
      if(item.reaction&&!Object.hasOwn(journalReactions,item.reaction)) field('Техническая реакция',item.reaction);
    }
    if(sourceBadge) head.append(sourceBadge);
    head.append(title);
    body.append(head);
    if(quoteText) {const q=document.createElement('div');q.className='operator-row-quote';q.textContent=quoteText;body.append(q);}
    if(typeof item.label==='string'&&item.label&&item.label!==title.textContent) {const detail=document.createElement('div');detail.className='operator-row-detail';detail.textContent=item.label;detail.setAttribute?.('translate','no');body.append(detail);}
    body.append(sigSlot,fields);
    li.append(time,body);
    // A compact read model for the same, role-authorized event stream. No extra I/O,
    // cache, retention or patient fields. The original journal retains full provenance.
    const actionTitle=title.textContent;let actor='device',x=actionTitle,raw=false,keyId=null,part='',detail=false;
    const speechInput=item.kind==='input'&&['text','voice'].includes(item.source);
    const ageNotice=quoteText==='Ответ о возрасте скрыт'&&['Получен ответ на вопрос о возрасте','Распознан ответ на вопрос о возрасте'].includes(item.label);
    if(speechInput&&quoteText&&!ageNotice&&item.recognized!==false){
      actor='child';x=quoteText;raw=true;part=item.source==='voice'?'Распознано ASR · возможны ошибки':'';
    }else if(speechInput&&ageNotice){x='Ответ о возрасте скрыт'}
    else if(item.kind==='input'&&item.source==='button'){keyId=Number.isInteger(item.button_id)&&item.button_id>=1&&item.button_id<=7?item.button_id:null;part=label({pressed:'Нажата',released:'Отпущена',hold:'Удержание',long_hold:'Удержание'},item.edge,'Кнопка')}
    else if(item.kind==='input'&&item.source==='handset'){x=item.handset==='up'?'Трубка поднята':item.handset==='down'?'Трубка положена':actionTitle}
    else if(item.kind==='output'){
      part=item.state==='planned'?'Запланировано':label(playbackStates,item.state,'');
      if(quoteText){actor='bear';x=quoteText;raw=true}
      else {x=item.label==='Личная реплика: текст не сохраняется'?item.label:'Точный текст записи недоступен';detail=true}
    }else if(item.kind==='game'&&item.phase==='result'&&item.result){part=label(gameResults,item.result);detail=true}
    else if(nameTitle){detail=true}
    // An input edge acknowledged by the engine isn't a failed operator action.
    // Unknown or safety-related rejections stay visible, and every event remains in Journal.
    const ordinary=item.kind==='decision'&&item.accepted===false&&(
      item.action==='ButtonReleased'&&['button_edge_ack','silent_hold_release_consumed','exhibition_menu_button_release_ignored'].includes(item.reason)
      ||item.action==='ButtonPressed'&&item.reason==='game_free_play');
    const audio=item.kind==='output'||item.kind==='playback';
    const responseId=audio&&typeof item.response_id==='string'&&/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(item.response_id)?item.response_id:null;
    if(!ordinary&&(item.kind!=='decision'||item.accepted!==true||returnedToMenu||nameTitle))li._clinic={seq:item.sequence,at:item.at,kind:item.kind,operator:item.source==='operator',actor,x,raw,keyId,state:part,detail,responseId,phase:audio?item.state:null,sessionStart:item.kind==='lifecycle'&&item.state==='started'};
    for(const element of [body.querySelector?.('.operator-row-quote'),...Array.from(fields.children||[]).filter(v=>v.tagName==='DD'&&['Вопрос','Ответ','Подсказка','Событие','Причина','Код'].includes(v.previousElementSibling?.textContent))])element?.setAttribute?.('translate','no');
    li.dataset.category=feedCategory(item,sig,confirmed);
    updateRowSignificance(li,sig);
    li.hidden=!matchesJournalFilter(li);
    journalRows.set(item.sequence,li);
    return li;
  }

  function renderSignificantList(list,visit) {
    const container=$('operator-significant-list'),panel=$('operator-significant-panel'),empty=$('operator-significant-empty');
    if(!container) return;
    const next=JSON.stringify([visit,list]);
    if(next===significantSignature)return;
    significantSignature=next;
    setText('operator-significant-count',String(list.length));
    if(panel) panel.dataset.empty=String(list.length===0);
    if(empty) empty.hidden=list.length>0;
    container.replaceChildren(...list.map(entry=>{
      const li=document.createElement('li');li.className='operator-significant-item';li.dataset.level=entry.level;li.dataset.sequence=String(entry.sequence);
      const meta=document.createElement('div');meta.className='operator-significant-meta';
      const stamp=new Date(entry.at);const time=document.createElement('time');
      time.textContent=localClock.format(stamp);time.dateTime=stamp.toISOString();
      meta.append(makeBadge(entry.badge,entry.level),time);
      const quote=document.createElement('p');quote.className='operator-significant-quote';quote.textContent=entry.text;
      const reason=document.createElement('p');reason.className='operator-significant-reason';reason.textContent=entry.reason;
      const jump=document.createElement('button');jump.type='button';jump.className='operator-significant-jump';jump.textContent='Показать в ленте';
      jump.addEventListener('click',()=>{
        const target=journalRows.get(entry.sequence);
        if(!target) return;
        if(target.hidden) setJournalFilter('all');
        target.dispatchEvent?.(new Event('clinic-reveal-record',{bubbles:true}));
        target.tabIndex=-1;
        target.focus?.({preventScroll:true});
        target.scrollIntoView?.({block:'center'});
        target.classList?.add('is-focused');
        setTimeout(()=>target.classList?.remove('is-focused'),1600);
      });
      li.append(meta,quote,reason,jump);
      return li;
    }));
  }

  function setJournalFilter(next) {
    journalFilter=next;
    if(typeof document.querySelectorAll==='function') {
      for(const btn of document.querySelectorAll('[data-journal-filter]')) {
        btn.setAttribute('aria-pressed',String(btn.dataset.journalFilter===next));
      }
    }
    applyJournalFilter();
  }

  function journalAtBottom() {
    const feed=$('operator-journal-feed');return feed.scrollHeight-feed.clientHeight-feed.scrollTop<=24;
  }
  function journalLatest() {
    if($('operator-journal-latest')) $('operator-journal-latest').hidden=journalAtBottom()||!$('operator-journal-feed').children.length;
  }
  function renderJournal(data) {
    if(!data||!['off','session','file'].includes(data.mode)) throw new Error('invalid_journal');
    if(data.mode==='off') {clearJournal();if($('operator-journal-feed'))$('operator-journal-feed').dataset.journalMode='off';if($('operator-journal-error'))$('operator-journal-error').hidden=true;setText('operator-journal-error','');setText('operator-journal-status','Журнал выключен');return;}
    if(!Array.isArray(data.events)||data.events.length>2048||data.events.some(item=>!item||!Number.isSafeInteger(item.sequence)||item.sequence<1||!journalKinds.has(item.kind)||typeof item.at!=='string'||!Number.isFinite(new Date(item.at).getTime()))) throw new Error('invalid_journal');
    if(new Set(data.events.map(item=>item.sequence)).size!==data.events.length) throw new Error('invalid_journal');
    const ordered=data.events.slice().sort((a,b)=>a.sequence-b.sequence);
    const nextVisit=typeof data.visit_id==='string'?data.visit_id:(ordered[0]?.at||'');
    // Extra fields are optional: old backends remain anonymous. No inference from speech.
    const a=data.addressing,byId=new Map(ordered.map(e=>[e.sequence,e]));
    const names=(a&&nextVisit&&a.visit_id===nextVisit&&Array.isArray(a.changes)?a.changes:[]).slice(0,2048).filter(v=>{
      const e=byId.get(v?.after);return e?.kind==='decision'&&e.accepted===true&&(v.name===null||
        (typeof v.name==='string'&&v.name.length<=64&&/^[\p{L}][\p{L} ’'-]*$/u.test(v.name)&&
        ['exhibition_age_question_started','exhibition_name_corrected'].includes(e.reason)))
    }).sort((a,b)=>a.after-b.after);
    const confirmed=acceptedNameDecisions(data,nextVisit,ordered);
    const nameRenderKey=JSON.stringify([journalLocale(),[...confirmed].sort((a,b)=>a-b)]);
    const signature=JSON.stringify([data.mode,nextVisit,ordered,data.error,data.unsaved,names,nameRenderKey]);
    if(signature===journalSignature) return;
    const {bySequence,list}=extractSignificant(ordered);
    const feed=$('operator-journal-feed'),follow=journalAtBottom()||nextVisit!==journalVisit,priorScroll=feed.scrollTop;
    feed._clinicVisit=nextVisit;feed.dataset.journalMode=data.mode;
    feed._addressing={names,spans:new Map()};for(const n of names){
      const e=byId.get(n.input);if(e?.kind!=='input'||!['voice','text'].includes(e.source)||typeof e.text!=='string'||
        !n.name||typeof n.literal!=='string'||n.literal.toLowerCase()!==n.name.toLowerCase()||!(n.input<n.after))continue;
      const pos=e.text.indexOf(n.literal);if(pos!==-1&&e.text.indexOf(n.literal,pos+1)===-1)
        feed._addressing.spans.set(n.input,{start:pos,end:pos+n.literal.length})
    }
    const priorCount=feed.children.length;
    if(nextVisit===journalVisit&&nameRenderKey===journalNameRenderKey&&ordered.length>=priorCount&&JSON.stringify(ordered.slice(0,priorCount))===journalEventsSignature) {
      for(const item of ordered.slice(0,priorCount)) {
        const existing=journalRows.get(item.sequence);
        if(existing) {
          const sig=bySequence.get(item.sequence);
          existing.dataset.category=feedCategory(item,sig,confirmed.has(item.sequence));
          updateRowSignificance(existing,sig);
          existing.hidden=!matchesJournalFilter(existing);
        }
      }
      feed.append(...ordered.slice(priorCount).map(item=>journalRow(item,bySequence.get(item.sequence),confirmed.has(item.sequence))));
    } else {
      journalRows.clear();
      feed.replaceChildren(...ordered.map(item=>journalRow(item,bySequence.get(item.sequence),confirmed.has(item.sequence))));
    }
    renderSignificantList(list,nextVisit);
    journalSignature=signature;journalVisit=nextVisit;journalEventsSignature=JSON.stringify(ordered);journalNameRenderKey=nameRenderKey;
    $('operator-journal-content').hidden=false;$('operator-journal-empty').hidden=ordered.length>0;
    setText('operator-journal-count',`Событий: ${ordered.length}`);
    const unsaved=data.unsaved===true||data.error?.code==='file_unavailable';
    setText('operator-journal-status',data.mode==='session'?'Текущий сеанс · хранится только в памяти':unsaved?'Не все события записаны в файл · показаны данные из памяти':'Локальная запись включена');
    const message=data.error&&typeof data.error.message==='string'?data.error.message:'';
    $('operator-journal-error').hidden=!message&&!unsaved;
    setText('operator-journal-error',message||(unsaved?'Запись в локальный файл не подтверждена. События показаны из памяти.':''));
    feed.scrollTop=follow?feed.scrollHeight:priorScroll;journalLatest();
  }
  async function refreshJournal(signal,current) {
    const response=await fetch('/stand/operator/session-journal',{cache:'no-store',credentials:'same-origin',signal});
    if(!response.ok) throw new Error(response.status===401?'auth':response.status===503?'access_unconfigured':'connection');
    const data=await response.json();if(current()) renderJournal(data);
  }
  function journalUnavailable(error) {
    clearJournal();setText('operator-journal-status','Журнал недоступен');$('operator-journal-error').hidden=false;
    setText('operator-journal-error',error.message==='auth'?'Нет доступа к журналу. Войдите в панель и обновите страницу.':error.message==='access_unconfigured'?'Доступ к журналу не настроен на сервере. Проверьте настройку доступа к стенду.':error.message==='invalid_journal'?'Не удалось прочитать формат журнала. Обновите страницу.':'Не удалось обновить журнал. Повторяем подключение; предыдущие записи скрыты.');
  }

  const helpOpen = kind => kind === 'help_button' || kind === 'help_voice';
  const helpLabel = kind => kind === 'help_button' ? 'Ребёнок нажал помощь' : 'Открыт раздел помощи';
  const noticeLabel = kind => kind === 'help_shared' ? 'Ребёнок заговорил в разделе помощи'
    : kind === 'child_complaint' ? 'Обращение: жалоба ребёнка' : 'Обращение: возможный дискомфорт';
  function lightLabel(h) {
    if(h.lighting!=='unavailable') return label(statuses,h.lighting);
    return label({checking:'Идёт проверка',write_timeout:'Запись не завершилась',transport:'Ошибка связи'},
      h.lighting_check,label(statuses,h.lighting));
  }
  function describe(item) {
    const d=item.data || {};
    const episode=Number.isSafeInteger(item.episode) ? ' №'+item.episode : '';
    if(item.kind==='event') return [label(events,d.event,'Событие устройства')+(Number.isInteger(d.button)&&d.button>=1&&d.button<=7?` ${d.button}`:''),''];
    if(item.kind==='state') return ['Смена режима',`${label(modes,d.from,'Другой режим')} → ${label(modes,d.to,'Другой режим')}`];
    if(item.kind==='error') return ['Техническая ошибка',label(components,d.component,'Компонент не определён; проверьте диагностику телефона.')];
    if(item.kind==='alert_opened'&&helpOpen(d.kind)) return [helpLabel(d.kind)+episode,'Телефон не заблокирован.'];
    if(item.kind==='alert_ended'&&helpOpen(d.kind)) return ['Раздел помощи закрыт'+episode,'Предварительный сигнал снят.'];
    if(item.kind==='alert_opened') return [(d.kind==='urgent_safety'?'Сигнал безопасности':'Запрошена помощь взрослого')+episode,'Локальный сигнал. Доставка и помощь не подтверждены.'];
    if(item.kind==='support_notice') return [noticeLabel(d.kind),d.kind==='help_shared'
      ?'Начался разговор, срочный запрос не подтверждён.':'Ребёнок сообщил о дискомфорте. Блокировка телефона не включалась.'];
    if(item.kind==='alert_ended') return ['Сигнал'+episode+' больше не активен','Режим или сеанс завершён. Подтверждения помощи взрослого нет.'];
    if(item.kind==='reset') return ['Сброс сеанса','История технических событий сохранена до перезапуска процесса.'];
    if(item.kind==='started') return ['Технический буфер запущен','Здесь сохраняются только технические события.'];
    if(item.kind==='health') return ['Состояние компонентов изменилось',`Контур: ${label(statuses,d.runtime)}. Трубка: ${label(statuses,d.handset)}. Звук: ${label(statuses,d.audio)}. Ввод: ${label(statuses,d.hid)}. Подсветка: ${lightLabel(d)}.`];
    return ['Техническое событие',''];
  }
  function row(item) {
    const li=document.createElement('li');li.dataset.level=item.level==='error'?'error':'info';
    const time=document.createElement('time');time.textContent=clock(item.at);time.dateTime=new Date(item.at*1000).toISOString();
    const body=document.createElement('div'),title=document.createElement('div'),detail=document.createElement('div');
    const [a,b]=describe(item);title.className='operator-row-title';title.textContent=a;detail.className='operator-row-detail';detail.textContent=b;
    body.append(title,detail);li.append(time,body);return li;
  }
  function renderItems() {
    const filter=$('operator-filter').value;
    const timeline=items.filter(i=>{
      if(['error','health','started','reset'].includes(i.kind)) return false;
      if(filter==='alerts') return i.kind==='alert_opened'||i.kind==='alert_ended'||i.kind==='support_notice';
      if(filter==='controls') return i.kind==='event'&&['HandsetLifted','HandsetPlaced','ButtonPressed','ButtonReleased','ButtonHeld','ButtonLongHeld','SessionStarted','SessionCancel'].includes(i.data?.event);
      if(filter==='audio') return i.kind==='event'&&['AudioStarted','AudioCompleted','AudioFailed','SpeechReceived','VoiceIntentReady'].includes(i.data?.event);
      return true;
    }).slice().reverse();
    const logs=items.filter(i=>['error','health','started','reset'].includes(i.kind)).slice().reverse();
    $('operator-timeline').replaceChildren(...timeline.map(row));$('operator-timeline-empty').hidden=timeline.length>0;
    $('operator-logs').replaceChildren(...logs.map(row));$('operator-logs-empty').hidden=logs.length>0;
  }
  const renewalDate = new Intl.DateTimeFormat('ru-RU', {
    timeZone:'Europe/Moscow', day:'numeric', month:'long', year:'numeric',
    hour:'2-digit', minute:'2-digit'
  });
  function showStoryDeadline(windowData, alertActive) {
    const note=$('operator-story-renewal'), detail=$('operator-story-detail');
    if(!note || !detail) return;
    const state=windowData?.state, stamp=windowData?.expires_at;
    const dated=['dated','renew','expired'].includes(state)
      && Number.isFinite(stamp) && stamp>0 && stamp<253402300800;
    const when=dated ? renewalDate.format(new Date(stamp*1000))+' МСК' : '';
    // A deadline says nothing about model availability. Only the full
    // operator sees it. Real calls always keep the attention panel to themselves.
    let warning='';
    if(state==='unverified') warning='Проверьте допуск генератора и валидатора «Своей сказки».';
    if(dated && state==='renew') warning='«Своя сказка». Проверьте генератор и валидатор до '+when+'.';
    if(dated && state==='expired') warning='«Своя сказка» недоступна. Срок допуска истёк '+when+'.';
    note.hidden=!warning || Boolean(alertActive);
    note.textContent=note.hidden ? '' : warning;
    detail.hidden=!dated && state!=='unverified';
    detail.textContent=dated ? '«Своя сказка». '+(state==='expired'?'Срок допуска истёк ':'Срок допуска до ')+when+'.'
      : state==='unverified' ? '«Своя сказка». Нет подтверждённого срока для обеих ролей.' : '';
  }
  function render(data) {
    if(!Number.isSafeInteger(data.cursor)||data.cursor<0||typeof data.stream!=='string'||!Array.isArray(data.items)) throw new Error('invalid');
    // An incomplete poll must never clear a previously visible alert.
    if(!Object.hasOwn(data,'alert') || (data.alert!==null &&
       !['help_button','help_voice','help_requested','urgent_safety'].includes(data.alert?.kind))) throw new Error('invalid');
    let itemsChanged=stream!==data.stream||data.gap;
    if(itemsChanged) items=[];
    const prior=new Set(items.map(i=>i.cursor));
    for(const item of data.items.slice(-240)) {
      if(Number.isSafeInteger(item.cursor)&&Number.isFinite(item.at)&&item.at>0&&item.at<1e12&&!prior.has(item.cursor)) {items.push(item);prior.add(item.cursor);itemsChanged=true;}
    }
    items=items.slice(-240);cursor=data.cursor;stream=data.stream;
    $('operator-gap').hidden=!data.gap;
    const alert=data.alert,provisional=helpOpen(alert?.kind);
    const active=provisional||alert&&['help_requested','urgent_safety'].includes(alert.kind);
    const nc=data.non_critical_alert,ncActive=!active&&nc&&['child_complaint','ambiguous_distress','help_shared'].includes(nc.kind);
    const alertEl=$('operator-alert');
    alertEl.dataset.active=String(Boolean(active));alertEl.dataset.stale='false';
    alertEl.dataset.level=provisional?'provisional':active?'urgent':(ncActive?'non_critical':'');
    const urgency=active&&!provisional?'assertive':'polite';
    if(typeof alertEl.setAttribute==='function'&&alertEl.getAttribute?.('aria-live')!==urgency) alertEl.setAttribute('aria-live',urgency);
    const badgeEl=$('operator-alert-badge'),boundaryEl=$('operator-alert-boundary');
    if(badgeEl) {
      badgeEl.hidden=!active&&!ncActive;
      badgeEl.dataset.tone=active?'urgent':'notice';
      statusText('operator-alert-badge',provisional?'РАЗДЕЛ ПОМОЩИ':active?'СРОЧНЫЙ СИГНАЛ':'ОБРАЩЕНИЕ');
    }
    if(boundaryEl) boundaryEl.hidden=!active&&!ncActive;
    statusText('operator-alert-title',provisional?helpLabel(alert.kind):active
      ?(alert.kind==='urgent_safety'?'Подойдите к ребёнку — сигнал безопасности':'Подойдите к ребёнку — запрос помощи')
      :(ncActive?noticeLabel(nc.kind):'Сигналов внимания нет'));
    const episodes=(Array.isArray(data.alerts)?data.alerts:[])
      .filter(a=>Number.isSafeInteger(a?.episode)&&['help_requested','urgent_safety'].includes(a.kind))
      .map(a=>'№'+a.episode+(a.kind==='urgent_safety'?' — безопасность':' — помощь'));
    let alertText=provisional
      ?'Телефон не заблокирован. Обратите внимание: запроса взрослого пока нет.'
      :active
      ?((episodes.length ? episodes.join(', ')+'. ' : '')+
        'Проверьте, кому нужна помощь. Текущий экран телефона может относиться к другому сеансу.')
      :ncActive&&nc.kind==='help_shared'?'Разговор начался. Телефон не заблокирован.'
      :(ncActive?'Ребёнок сообщил о дискомфорте. Телефон продолжает работу без блокировки; проверьте фразу в ленте.'
      :'Обычные обращения и срочные сигналы появятся здесь.');
    // Startup and physical holder hints never override a live visit or an alert.
    const h=data.health||{};
    showStoryDeadline(h.story_renewal, active || ncActive);
    const physicalIdle=h.hardware_mode==='physical'&&h.handset==='down'
      &&!active&&!ncActive&&['idle','session_closed','awaiting_handset'].includes(data.mode);
    const warming=physicalIdle&&['BOOTING','WARMING_UP'].includes(h.runtime);
    const healthy=h.phone_connected===true && h.runtime==='READY' && h.status!=='degraded'
      && h.hid==='active' && h.audio_input_ready!==false && h.audio_output_ready!==false
      && h.audio!=='unavailable' && h.lighting!=='unavailable';
    const readyIdle=physicalIdle&&healthy;
    const waiting=readyIdle&&data.mode==='awaiting_handset'&&h.pickup_hint!=='reseat_handset';
    const reseat=readyIdle&&h.pickup_hint==='reseat_handset';
    const legacyIdle=readyIdle&&!waiting&&!Object.hasOwn(h,'pickup_hint');
    const handsetLabel=reseat?'Проверьте контакт':legacyIdle?'Ожидание снятия':label(statuses,h.handset);
    const physical=h.hardware_mode==='physical';
    const failed=[];
    if(h.audio_input_ready===false) failed.push('микрофон');
    if(h.audio_output_ready===false || h.audio==='unavailable') failed.push('динамик');
    if(h.hid && !['unknown','active','simulated'].includes(h.hid)) failed.push('кнопки и трубку');
    if(h.lighting==='unavailable') failed.push('подсветку');
    const disconnected=physical&&h.phone_connected===false&&['device_disconnected','device_unavailable'].includes(h.hid)
      &&h.audio==='unavailable'&&h.lighting==='unavailable';
    const phoneLabel=h.hardware_mode==='simulator'?'Симулятор (не физический телефон)':
      disconnected?'Нет связи с устройствами':h.phone_connected===true?'Подключён по USB':
      h.phone_connected===false?'Не готов':'Неизвестно';
    const fields=[['Телефон',phoneLabel],['Контур',label(statuses,h.runtime)],['Трубка',handsetLabel],['Звук',label(statuses,h.audio)],['Кнопки',label(statuses,h.hid)],['Подсветка',lightLabel(h)],['Задано каналов',h.lighting==='unavailable'?'Нет данных':Number.isInteger(h.lit_channels)&&h.lit_channels>=0&&h.lit_channels<=18?`${h.lit_channels} из 18`:'Неизвестно']];
    if(physical){
      const directions=[['Микрофон',h.audio_input_ready],['Динамик',h.audio_output_ready]]
        .filter(([,ready])=>typeof ready==='boolean')
        .map(([name,ready])=>[name,ready?'Доступен':'Недоступен']);
      if(directions.length===2)fields.splice(3,1,...directions);
      else fields.splice(4,0,...directions);
    }
    const nextHealthSignature=JSON.stringify(fields);
    if(healthSignature!==nextHealthSignature) {
      $('operator-health').replaceChildren(...fields.map(([a,b])=>{const div=document.createElement('div'),dt=document.createElement('dt'),dd=document.createElement('dd');div.dataset.clinicHealth=a;div.dataset.clinicValue=b;dt.textContent=a;dd.textContent=b;div.append(dt,dd);return div;}));
      healthSignature=nextHealthSignature;
    }
    const put=(id,val)=>{if(id==='operator-alert-text')alertText=val;else statusText(id,val);};
    put('operator-health-title','Состояние компонентов');
    const isIdleMode=m=>['idle','session_closed','awaiting_handset','profile_ready','unknown'].includes(m);
    const sessionActive=h.handset==='up'||(typeof data.mode==='string'&&!isIdleMode(data.mode));
    const missing=!h.runtime || h.runtime==='unknown' || (h.hardware_mode==='physical'&&h.phone_connected==null);
    const limited=h.runtime==='DEGRADED'||h.status==='degraded'||(physical&&(h.phone_connected===false||failed.length>0));
    // A hardware safety stop can outlast the fault. Do not invite a
    // second pickup or show an interrupted visit as an active conversation.
    const stopped=physical&&data.mode==='safety_stop'&&!active&&!ncActive;
    const lightIssue=physical&&!active&&!ncActive&&!disconnected&&!missing&&h.lighting==='unavailable'
      &&['checking','write_timeout','transport'].includes(h.lighting_check);
    const lightPending=lightIssue&&h.lighting_check==='checking';
    const needsHangup=stopped&&healthy&&h.handset==='up';
    if((ncActive||provisional)&&physical&&(limited||data.mode==='safety_stop')) {
      put('operator-alert-text',provisional?'Открыт раздел помощи. Проверьте, нужна ли помощь ребёнку.':
        'Обратите внимание на ребёнка. Работа телефона прервана.');
    }
    alertEl.dataset.device=(!active&&!ncActive&&physical&&(lightIssue||stopped||(!warming&&limited)))?'limited':'';
    const primaryEl=$('operator-primary-state');
    if(primaryEl) {
      statusText('operator-primary-state',lightPending?'Проверяем подсветку':lightIssue?'Сбой подсветки':
        needsHangup?'Сеанс остановлен':stopped&&disconnected?'Телефон не подключён':
        stopped&&!missing&&limited?'Телефон не готов':
        warming?'Идёт запуск':reseat?'Проверьте трубку':
        waiting?'Ждём подъёма трубки':missing?'Нет данных об устройстве':
        disconnected&&!sessionActive?'Телефон не подключён':
        limited&&physical&&!sessionActive&&h.phone_connected===false?'Телефон не готов':
        limited?(sessionActive?'Сессия активна · есть ограничения':'Проверьте готовность'):
        sessionActive?'Сессия активна':'Ожидание');
      primaryEl.dataset.state=lightIssue||stopped?'disconnected':warming?'idle':
        (reseat||disconnected||missing||limited)?'disconnected':sessionActive||waiting?'active':'idle';
      if(lightIssue) {
        put('operator-alert-text',lightPending?'Дождитесь конца проверки подсветки.':
          (h.lighting_check==='write_timeout'?'Телефон не успел передать команды подсветки. ':'')+
          'Проверьте питание и кабель подсветки. Телефон повторит проверку сам.');
      } else if(needsHangup) {
        put('operator-alert-text','Сначала положите трубку. Дождитесь режима ожидания перед новым разговором.');
      } else if(!active&&!ncActive && (disconnected||missing||limited)) {
        put('operator-alert-text',disconnected?'Проверьте USB и питание телефона.':
          missing?'Дождитесь данных об устройстве или обновите панель.':
          physical&&failed.length?'Проверьте '+failed.join(', ')+'.':'Проверьте состояние компонентов телефона.');
      }
    }
    put('operator-handset-state',needsHangup?'Положите трубку':warming&&!lightIssue?'Дождитесь готовности, затем снимите трубку':
      waiting?'Выбор сохранён. Снимите трубку на телефоне.':
      reseat?'Положите трубку на 2–3 с, затем снимите снова':
      legacyIdle?'Если трубка уже снята, положите её на 2–3 с и снимите снова':
      h.handset==='up'?'Трубка поднята':h.handset==='down'?'Трубка положена':'Трубка: неизвестно');
    statusText('operator-alert-text',alertText);
    statusText('operator-mode',`Режим: ${label(modes,data.mode,'другой режим')}`);
    put('operator-venue-badge','Клиника «Наше Здоровье» · Санкт-Петербург');
    if($('operator-status-bar')&&$('operator-status-bar').dataset.stale!=='false') $('operator-status-bar').dataset.stale='false';
    lastSampledAt=Number.isFinite(data.sampled_at)&&data.sampled_at>0&&data.sampled_at<1e12?data.sampled_at:null;
    statusText('operator-updated',lastSampledAt?`Обновлено ${clock(lastSampledAt)} МСК`:'Время снимка неизвестно');
    statusText('operator-connection','На связи');$('operator-connection').classList.remove('offline');$('operator-error').hidden=true;
    if(itemsChanged)renderItems();
  }
  async function refresh() {
    if(document.body?.dataset?.operatorView==='status') {
      setText('operator-journal-status','Журнал недоступен в режиме просмотра состояния.');
      return pollIndependently(statusPoll,refreshStatus,statusUnavailable);
    }
    const journal=pollIndependently(journalPoll,refreshJournal,journalUnavailable);
    const status=pollIndependently(statusPoll,refreshStatus,statusUnavailable);
    return Promise.all([status,journal]);
  }
  async function refreshStatus(signal,current) {
    const params=new URLSearchParams({after:String(cursor),stream});
    const full=document.body?.dataset?.operatorView!=='status';
    if(full&&statusPoll.waitRevision!==null) {
      params.set('observation_revision',String(statusPoll.waitRevision));
      params.set('wait_ms','800');
    }
    const response=await fetch(`/stand/operator?${params}`,{cache:'no-store',credentials:'same-origin',signal});
    if(!response.ok) throw new Error(response.status===401?'auth':'connection');
    const data=await response.json();if(current()) {
      render(data);
      // Negotiate on every response. Previous servers and a saturated wait
      // queue retain the original independent one-second poll cadence.
      statusPoll.waitRevision=full&&response.headers?.get('X-Operator-Wait')==='1'
        &&Number.isSafeInteger(data.observation_revision)&&data.observation_revision>=0
          ?data.observation_revision:null;
    }
  }
  function statusUnavailable(error) {
    statusPoll.waitRevision=null;
    showStoryDeadline(null, false);
    statusText('operator-connection','Нет связи');$('operator-connection').classList.add('offline');
    if($('operator-primary-state')) {statusText('operator-primary-state','Нет связи');$('operator-primary-state').dataset.state='offline';}
    if($('operator-status-bar')&&$('operator-status-bar').dataset.stale!=='true') $('operator-status-bar').dataset.stale='true';
    statusText('operator-updated',lastSampledAt?`Последний снимок ${clock(lastSampledAt)} МСК · данные устарели`:'Нет свежих данных');
    const alert=$('operator-alert');
    alert.dataset.stale='true';alert.dataset.device='';
    statusText('operator-health-title',lastSampledAt?'Состояние компонентов · данные устарели':'Состояние компонентов · нет свежих данных');
    statusText('operator-handset-state','Положение трубки неизвестно');
    statusText('operator-mode','Режим неизвестен');
    if(alert.dataset.level) {
      // Keep the last call visible until a valid sample resolves it.
      statusText('operator-alert-text','Последний известный сигнал. Проверьте состояние на месте.');
    } else {
      statusText('operator-alert-title','Нет свежих данных о сигналах');
      statusText('operator-alert-text','Проверьте телефон на месте и обновите панель.');
    }
    $('operator-error').hidden=false;
    $('operator-error').textContent=error.message==='auth'?'Нет доступа. Откройте панель и войдите, затем обновите эту страницу.':'Нет связи с сервером. Последние данные могут быть устаревшими; актуальность сигналов не подтверждена.';
  }
  function stopPoll(poll) {
    clearTimeout(poll.timer);poll.timer=null;
    const request=poll.request;poll.request=null;
    if(request) {clearTimeout(request.timeout);request.controller.abort();}
  }
  function pollIndependently(poll,read,unavailable) {
    clearTimeout(poll.timer);poll.timer=null;
    if(stopped||document.hidden||poll.request) return;
    const request={controller:new AbortController(),timeout:null};poll.request=request;
    const current=()=>poll.request===request&&!stopped&&!document.hidden;
    const finish=()=>{
      clearTimeout(request.timeout);
      if(poll.request!==request) return;
      poll.request=null;
      // Status-only and journal polling never inherit the negotiated wait.
      const delay=poll===statusPoll&&poll.waitRevision!==null?200:1000;
      if(!stopped&&!document.hidden) poll.timer=setTimeout(()=>pollIndependently(poll,read,unavailable),delay);
    };
    request.timeout=setTimeout(()=>{
      if(!current()) return;
      request.controller.abort();
      try {unavailable(new Error('connection'));} finally {finish();}
    },5000);
    // The two channels share no request owner, timeout or scheduling step.
    // A late response after a timeout or hidden page cannot paint or reschedule.
    return (async()=>{
      try {await read(request.controller.signal,current);}
      catch(error) {if(current()) unavailable(error);}
      finally {finish();}
    })();
  }
  $('operator-refresh').addEventListener('click',()=>{statusPoll.waitRevision=null;stopPoll(statusPoll);refresh();});
  $('operator-filter').addEventListener('change',renderItems);
  if(typeof document.querySelectorAll==='function') {
    for(const btn of document.querySelectorAll('[data-journal-filter]')) {
      btn.addEventListener('click',()=>setJournalFilter(btn.dataset.journalFilter||'all'));
    }
  }
  $('operator-journal-feed').addEventListener('scroll',journalLatest);
  $('operator-journal-latest').addEventListener('click',()=>{const feed=$('operator-journal-feed');feed.scrollTop=feed.scrollHeight;feed.focus();journalLatest();});
  const stopPolls=()=>{statusPoll.waitRevision=null;stopPoll(statusPoll);stopPoll(journalPoll);};
  document.addEventListener('visibilitychange',()=>{if(document.hidden) stopPolls();else refresh();});
  window.addEventListener('pagehide',()=>{stopped=true;stopPolls();clearJournal();});
  window.addEventListener('pageshow',()=>{stopped=false;refresh();});
  refresh();
})();
