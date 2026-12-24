(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  if (!$('operator-settings')) return;
  const endpoint = '/stand/operator/settings';
  const groupOrder = ['audio','lighting','dialogue'];
  const groups = {audio:'Звук',voice:'Голос',lighting:'Подсветка',conversation:'Диалог',session:'Сеанс',interaction:'Взаимодействие',llm:'Диалог',dialogue:'Диалог',tts:'Звук'};
  const modes = {next_playback:'Со следующего воспроизведения',next_capture:'После завершения сессии, при опущенной трубке',next_action:'Со следующего действия',next_effect:'Со следующего светового эффекта',next_turn:'Со следующего ответа',next_session:'После завершения сессии',restart:'После перезапуска',immediate:'Сразу'};
  const supportedTypes = new Set(['bool','int','float','enum']);
  let snapshot = null, busy = false, available = false, conflict = false, freshConflict = false, pendingTimer = null;
  let drafts = new Map(), rows = new Map(), controller = null;
  const node = (tag, text, className) => {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (className) item.className = className;
    return item;
  };
  const equal = (a,b) => a === b;
  const options = p => Array.isArray(p.options) ? p.options.map(o => typeof o === 'object' && o !== null ? o : {value:o,label:String(o)}) : [];
  const editable = p => p.supported !== false && supportedTypes.has(p.type);
  const format = (p,value) => {
    if (value === undefined || value === null) return 'не задано';
    if (p.type === 'bool') return value ? 'Включено' : 'Выключено';
    if (p.type === 'enum') {
      const option = options(p).find(o => equal(o.value,value));
      return option ? String(option.label ?? option.value) : 'неизвестное значение';
    }
    return String(value) + (p.unit ? ' ' + p.unit : '');
  };
  function read(p,raw) {
    if (p.type === 'bool') return {value:raw === true};
    if (p.type === 'enum') {
      const option = options(p).find(o => String(o.value) === String(raw));
      return option ? {value:option.value} : {error:'Выберите значение из списка.'};
    }
    if (String(raw).trim() === '') return {error:'Укажите число.'};
    const value = Number(raw);
    if (!Number.isFinite(value) || (p.type === 'int' && !Number.isInteger(value))) return {error:p.type === 'int' ? 'Укажите целое число.' : 'Укажите число.'};
    if (Number.isFinite(p.min) && value < p.min) return {error:'Минимум: ' + format(p,p.min) + '.'};
    if (Number.isFinite(p.max) && value > p.max) return {error:'Максимум: ' + format(p,p.max) + '.'};
    return {value};
  }
  function changes() {
    const result = {}, errors = {};
    if (!snapshot) return {result,errors};
    for (const p of snapshot.parameters) {
      if (!editable(p) || !drafts.has(p.key)) continue;
      const parsed = read(p,drafts.get(p.key));
      if (parsed.error) errors[p.key] = parsed.error;
      else if (!equal(parsed.value,p.value)) result[p.key] = parsed.value;
    }
    const current = key => {
      const p = snapshot.parameters.find(item=>item.key===key);
      return p ? read(p,drafts.has(key)?drafts.get(key):p.value).value : undefined;
    };
    const first = current('tts.first_chunk_chars'), later = current('tts.max_chunk_chars');
    if (Number.isFinite(first) && Number.isFinite(later) && first > later)
      errors['tts.first_chunk_chars'] = 'Первый речевой блок не должен быть больше размера речевого блока.';
    return {result,errors};
  }
  const dirty = () => {const c=changes();return Object.keys(c.result).length + Object.keys(c.errors).length;};
  function setError(message) {
    $('operator-settings-error').textContent = message;
    $('operator-settings-error').hidden = !message;
  }
  function fieldError(key,message) {
    const row = rows.get(key);
    if (!row) return;
    row.error.textContent = message || '';
    row.error.hidden = !message;
    row.input.setAttribute('aria-invalid',message ? 'true' : 'false');
  }
  // The text filter and the category are independent projections of these rows.
  // Reveal invalid controls before moving focus; keep unrelated filters and drafts.
  function revealInvalid(keys) {
    const first = keys.map(key => rows.get(key)).find(row => row && !row.input.disabled);
    if (!first) return;
    $('operator-settings-fields').dispatchEvent?.(new Event('clinic-reveal-invalid'));
    if (!document.body?.dataset?.clinicPhone || document.body.dataset.clinicPhone === 'params') first.input.focus();
  }
  function rowState(p) {
    const row = rows.get(p.key);
    const parsed = drafts.has(p.key) ? read(p,drafts.get(p.key)) : {value:p.value};
    const modified = Boolean(parsed.error) || !equal(parsed.value,p.value);
    row.root.dataset.modified = String(modified);
    if (!editable(p)) row.state.textContent = 'Недоступно';
    else if (modified) row.state.textContent = 'Не сохранено';
    else if (p.status === 'applied' && equal(p.value,p.applied_value)) row.state.textContent = 'Применено';
    else if (p.status === 'unsupported') row.state.textContent = 'Недоступно';
    else row.state.textContent = 'Сохранено';
    row.root.dataset.clinicMode = p.apply_mode || '';
    row.state.dataset.state = !editable(p) ? 'unsupported' : modified ? 'draft' : p.status === 'applied' && equal(p.value,p.applied_value) ? 'applied' : 'pending';
  }
  function schedulePendingRefresh() {
    clearTimeout(pendingTimer);
    pendingTimer = null;
    if (busy || !available || conflict || dirty() || (typeof document !== 'undefined' && document.hidden)) return;
    const hasPending = Boolean(snapshot?.parameters?.some(p => editable(p) && p.status === 'pending_next_action'));
    if (!hasPending) return;
    pendingTimer = setTimeout(() => { if (!busy && !dirty()) load(); }, 3000);
  }
  function controls() {
    const count = dirty();
    $('operator-settings').setAttribute('aria-busy',String(busy));
    $('operator-settings-refresh').disabled = busy;
    $('operator-settings-save').disabled = busy || !available || conflict || !count;
    $('operator-settings-save').textContent = busy ? 'Сохраняем…' : 'Сохранить изменения';
    $('operator-settings-defaults').disabled = busy || !available || !snapshot || !snapshot.parameters.some(editable);
    $('operator-settings-draft').textContent = count ? 'Несохранённых параметров: ' + count : 'Нет несохранённых изменений';
    $('operator-settings-conflict').hidden = !conflict;
    $('operator-settings-keep').hidden = !freshConflict;
    $('operator-settings-keep').disabled = busy || !available;
    $('operator-settings-discard').disabled = busy;
    for (const p of snapshot?.parameters || []) rows.get(p.key).input.disabled = busy || !available || !editable(p);
    schedulePendingRefresh();
  }
  function render() {
    rows = new Map();
    const fields = $('operator-settings-fields');
    fields.replaceChildren();
    const sections = new Map();
    const sorted = [...snapshot.parameters.entries()].sort(([,a],[,b]) => {
      const ia = groupOrder.indexOf(String(a.group || ''));
      const ib = groupOrder.indexOf(String(b.group || ''));
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
    for (const [index,p] of sorted) {
      const group = String(p.group || 'Прочее');
      if (!sections.has(group)) {
        const fieldset=node('fieldset',undefined,'operator-settings-group'), legend=node('legend',groups[group] || group);
        fieldset.dataset.clinicGroupKey=group;
        fieldset.append(legend);fields.append(fieldset);sections.set(group,fieldset);
      }
      const id='operator-setting-' + index;
      const root=node('div',undefined,'operator-setting'), details=node('div',undefined,'operator-setting-details');
      if(!editable(p)){root.tabIndex=0;root.setAttribute('aria-label',String(p.label||'Настройка'))}root.dataset.clinicKey=p.key;root._clinicParam={label:p.label,description:p.description,reason:p.reason||'',applies:modes[p.apply_mode]||'',value:p.value,applied:p.applied_value,min:p.min,max:p.max,step:p.step,preset:p.default,unit:p.unit,supported:editable(p)};
      const label=node('label',String(p.label || 'Настройка'));label.htmlFor=id;
      const description=node('p',String(p.description || ''),'operator-setting-description');description.id=id+'-description';
      const limits=[];
      if (Number.isFinite(p.min)) limits.push('от ' + format(p,p.min));
      if (Number.isFinite(p.max)) limits.push('до ' + format(p,p.max));
      if (Number.isFinite(p.step)) limits.push('шаг ' + format(p,p.step));
      limits.push('по умолчанию: ' + format(p,p.default));
      if (editable(p) && modes[p.apply_mode]) limits.push('применение: ' + modes[p.apply_mode].toLocaleLowerCase('ru-RU'));
      const hint=node('p',limits.join('\n'),'operator-setting-hint');hint.id=id+'-hint';
      const reason = !supportedTypes.has(p.type) ? 'Этот тип настройки не поддерживается текущей версией панели.' : p.supported === false ? String(p.reason || 'Изменение не поддерживается текущим устройством.') : '';
      const unavailable=node('p',reason,'operator-setting-reason');unavailable.id=id+'-reason';unavailable.hidden=!reason;
      details.append(label,description,hint,unavailable);
      const control=node('div',undefined,'operator-setting-control');
      const input=node(p.type === 'enum' ? 'select' : 'input');input.id=id;
      if (p.type === 'enum') for (const o of options(p)) {const option=node('option',String(o.label ?? o.value));option.value=String(o.value);input.append(option);}
      else if (p.type === 'bool') input.type='checkbox';
      else {input.type='number';input.inputMode=p.type === 'int' ? 'numeric' : 'decimal';if(Number.isFinite(p.min))input.min=String(p.min);if(Number.isFinite(p.max))input.max=String(p.max);input.step=Number.isFinite(p.step)?String(p.step):p.type === 'int'?'1':'any';}
      const raw=drafts.has(p.key)?drafts.get(p.key):p.value;
      if(p.type === 'bool')input.checked=raw === true;else input.value=raw === null || raw === undefined ? '' : String(raw);
      const state=node('p',undefined,'operator-setting-state');state.id=id+'-state';
      const applied=node('p',p.applied_value === null || p.applied_value === undefined ? 'Текущее применение не подтверждено' : 'Сейчас: ' + format(p,p.applied_value),'operator-setting-applied');applied.hidden=p.supported === false;
      const error=node('p','','operator-setting-field-error');error.id=id+'-error';error.hidden=true;
      input.setAttribute('aria-describedby',description.id+' '+hint.id+' '+unavailable.id+' '+state.id+' '+error.id);
      input.setAttribute('aria-invalid','false');
      input.addEventListener(p.type === 'bool' || p.type === 'enum' ? 'change' : 'input',() => {
        const raw=p.type === 'bool'?input.checked:input.value, parsed=read(p,raw);
        if(!parsed.error && equal(parsed.value,p.value))drafts.delete(p.key);else drafts.set(p.key,raw);
        fieldError(p.key,'');
        if(p.key==='tts.max_chunk_chars' || p.key==='tts.first_chunk_chars') fieldError('tts.first_chunk_chars','');
        rowState(p);controls();
      });
      const timing=node('span',editable(p)?modes[p.apply_mode]||'Неизвестно':'Недоступно','setting-timing');
      control.append(input,timing,state,applied,error);root.append(details,control);sections.get(group).append(root);
      rows.set(p.key,{root,input,state,error});rowState(p);
    }
    $('operator-settings-form').hidden=false;
    const restart=snapshot.restart || {};
    $('operator-settings-restart').textContent=restart.supported ? 'Настройки с отметкой «После перезапуска» применятся при следующем запуске телефона.' : 'Перезапуск из панели недоступен. ' + String(restart.reason || 'Используйте установленный порядок запуска.');
    $('operator-settings-restart').hidden=false;
    controls();
  }
  function validSnapshot(data) {
    return data && data.schema_version !== undefined && typeof data.revision === 'string' && typeof data.csrf_token === 'string' && Array.isArray(data.parameters) && data.parameters.every(p => p && typeof p.key === 'string' && p.key.length > 0 && typeof p.type === 'string') && new Set(data.parameters.map(p=>p.key)).size === data.parameters.length;
  }
  async function request(method,body) {
    controller=new AbortController();
    const timeout=setTimeout(()=>controller?.abort(),15000);
    try {
      const headers={Accept:'application/json'};
      if(method==='PATCH'){headers['Content-Type']='application/json';headers['If-Match']=snapshot.revision;headers['x-operator-csrf']=snapshot.csrf_token;}
      const response=await fetch(endpoint,{method,headers,credentials:'same-origin',cache:'no-store',signal:controller.signal,...(body?{body:JSON.stringify(body)}:{})});
      let data;try{data=await response.json();}catch{data=null;}
      if(!response.ok){const error=new Error(data?.error?.message || 'Не удалось получить настройки.');error.status=response.status;error.fields=data?.error?.fields;throw error;}
      if(!validSnapshot(data))throw new Error('Формат настроек не поддерживается. Обновите страницу.');
      return {...data,parameters:data.parameters.map(p=>({...p,type:({integer:'int',number:'float'})[p.type] || p.type}))};
    } finally {clearTimeout(timeout);controller=null;}
  }
  function failure(error) {
    if(error.status===409){conflict=true;freshConflict=false;$('operator-settings-conflict-text').textContent='Настройки изменились в другом окне. Черновик сохранён. Обновите настройки, затем выберите, какие значения оставить.';setError('Не удалось сохранить: версия настроек изменилась.');}
    else if(error.status===401 || error.status===403){available=false;setError('Нет доступа к настройкам. Войдите в панель и обновите страницу.');}
    else if(error.status===503 || error.name==='AbortError' || error instanceof TypeError){available=false;setError('Настройки сейчас недоступны. Черновик сохранён; проверьте соединение и нажмите «Обновить настройки».');}
    else {if(!error.status)available=false;setError('Не удалось сохранить: ' + error.message);if(error.status===422 && error.fields && typeof error.fields==='object')for(const [key,value]of Object.entries(error.fields))fieldError(key,Array.isArray(value)?value.join(' '):String(value));}
    $('operator-settings-status').textContent=[401,403,409,422].includes(error.status)?'Изменения не применены этой попыткой.':'Результат не подтверждён. Обновите настройки; черновик сохранён.';
  }
  async function load(discard=false) {
    if(busy)return;
    clearTimeout(pendingTimer);pendingTimer=null;
    busy=true;setError('');controls();
    $('operator-settings-status').textContent='Обновление настроек…';
    try {
      const data=await request('GET');
      const hadDraft=dirty()>0, revisionChanged=snapshot && data.revision!==snapshot.revision;
      if(discard){drafts.clear();conflict=false;freshConflict=false;}
      else if(hadDraft && (revisionChanged || conflict)){
        conflict=true;freshConflict=true;
        $('operator-settings-conflict-text').textContent='Загружены актуальные настройки. Ваш черновик сохранён. Примите сохранённые значения или оставьте черновик для проверки и последующего сохранения.';
      }
      snapshot=data;available=true;
      const keys=new Set(data.parameters.map(p=>p.key));for(const key of drafts.keys())if(!keys.has(key))drafts.delete(key);
      render();$('operator-settings-status').textContent=conflict?'Есть конфликт версий; выберите значения ниже.':'';
    }catch(error){failure(error);}finally{busy=false;controls();}
  }
  async function save(event) {
    event.preventDefault();
    if(busy || !available || conflict || !snapshot)return;
    setError('');for(const key of rows.keys())fieldError(key,'');
    const {result,errors}=changes();
    if(Object.keys(errors).length){for(const [key,message]of Object.entries(errors))fieldError(key,message);setError('Проверьте выделенные значения. Изменения не отправлены.');revealInvalid(Object.keys(errors));return;}
    if(!Object.keys(result).length)return;
    let invalidKeys=[];
    busy=true;controls();$('operator-settings-status').textContent='Сохранение настроек…';
    try{snapshot=await request('PATCH',{revision:snapshot.revision,changes:result});drafts.clear();available=true;conflict=false;freshConflict=false;render();$('operator-settings-status').textContent='Сохранено. Статус применения указан у каждого параметра.';}
    catch(error){failure(error);if(error.status===422)invalidKeys=Object.keys(error.fields||{});}
    finally{busy=false;controls();}
    revealInvalid(invalidKeys);
  }
  $('operator-settings-refresh').addEventListener('click',()=>load());
  $('operator-settings-discard').addEventListener('click',()=>load(true));
  $('operator-settings-keep').addEventListener('click',()=>{if(busy || !freshConflict)return;conflict=false;freshConflict=false;setError('');$('operator-settings-status').textContent='Черновик оставлен. Проверьте значения и нажмите «Сохранить изменения».';controls();});
  $('operator-settings-defaults').addEventListener('click',()=>{if(busy || !available)return;for(const p of snapshot.parameters)if(editable(p)){if(equal(p.default,p.value))drafts.delete(p.key);else drafts.set(p.key,p.type==='bool'?p.default:String(p.default));}setError('');render();$('operator-settings-status').textContent='Значения по умолчанию загружены в черновик. Для применения нажмите «Сохранить изменения».';});
  $('operator-settings-form').addEventListener('submit',save);
  window.addEventListener('beforeunload',event=>{if(dirty()){event.preventDefault();event.returnValue='';}});
  window.addEventListener('pagehide',()=>{clearTimeout(pendingTimer);controller?.abort();});
  if(typeof document!=='undefined' && typeof document.addEventListener==='function'){
    document.addEventListener('visibilitychange',()=>{if(!document.hidden)schedulePendingRefresh();});
  }
  load();
})();
