// Render known diagnostic machine values for humans; unknown codes remain visible verbatim.
const tri=(ru,en,zh)=>({ru,en,zh});
const states={
 connected:tri('Подключён','Connected','已连接'),disconnected:tri('Нет связи','Disconnected','未连接'),
 reconnecting:tri('Подключаемся','Reconnecting','正在重连'),degraded:tri('Ограничен','Degraded','受限'),
 unknown:tri('Нет данных','Unknown','未知'),ok:tri('В норме','OK','正常'),ready:tri('Готов','Ready','就绪'),
 'not ready':tri('Не готов','Not ready','未就绪'),usable:tri('Работает','Usable','可用'),
 available:tri('Доступен','Available','可用'),unavailable:tri('Недоступен','Unavailable','不可用'),
 approved:tri('Одобрено','Approved','已批准'),'not approved':tri('Не одобрено','Not approved','未批准'),
 'auth required':tri('Нужен вход','Sign-in required','需要登录'),error:tri('Ошибка','Error','错误'),
 standby:tri('Ожидание','Standby','待机'),none:tri('Нет сеанса','No session','无会话'),
 idle:tri('Ожидание','Idle','空闲'),ended:tri('Завершён','Ended','已结束'),active:tri('Активен','Active','进行中'),
 'session mode':tri('Ожидание','Session mode','会话模式'),'session active':tri('Сеанс активен','Session active','会话进行中'),
 inactive:tri('Не играет','Not playing','未播放'),accepted:tri('Принято','Accepted','已接受'),
 preparing:tri('Подготовка','Preparing','正在准备'),playing:tri('Воспроизведение','Playing','播放中'),
 paused:tri('Пауза','Paused','已暂停'),pausing:tri('Пауза…','Pausing…','正在暂停'),
 resuming:tri('Продолжение…','Resuming…','正在继续'),menu:tri('Выбор сказки','Story selection','选故事'),
 'paused · checkpoint pending':tri('Пауза, сохранение позиции','Paused, saving position','暂停，保存进度'),
 'paused · resume available':tri('Пауза, можно продолжить','Paused, can resume','已暂停，可以继续'),
 'audio_processing':tri('Обработка звука','Audio processing','处理音频'),
 'physical hardware unavailable':tri('Телефон недоступен','Physical phone unavailable','实体电话不可用'),
 digit:tri('Цифра','Digit','数字'),fill:tri('Заливка','Fill','底色'),
 'bear emblem':tri('Мишка','Bear emblem','小熊图标'),'weather emblem':tri('Погода','Weather emblem','天气图标'),
 compensation:tri('Компенсация','Compensation','补偿'),
 on:tri('Вкл.','On','开启'),off:tri('Выкл.','Off','关闭'),
 'lights off':tri('Подсветка выключена','Lights off','灯光关闭'),
 'wave idle':tri('Подсветка задана','Lighting set','灯光已设定'),
 'wave held · digits':tri('Волна: цифры','Wave held: digits','波动：数字'),
 'wave held · all':tri('Волна: все каналы','Wave held: all','波动：全部'),
};
const seen='#live-status,#live-latency,#live-tokens,#runtime-status-list b,#health,#wave-state,#degraded-reason,#story-playback,#story-playback-badge,#story-last-event,#session-mode-label,#state,.led-element-kind,.led-element-state';
export function diagnosticCopy(parent,raw,lang){
 if(typeof raw!=='string'||!parent.closest('#engineer-root')||!parent.matches(seen))return null;
 const v=raw.trim(),code=v.toLowerCase(),pick=k=>states[k]?.[lang];
 if(parent.id==='live-status'){
  const parts=v.split(' · '), state=pick(parts[0].toLowerCase());
  if(!state)return null;
  const node=parts.slice(1).join(' · ');
  return node&&node!=='—'?state+' · '+node:state;
 }
 if(parent.id==='live-latency'){
  const ms=v.match(/^(\d+(?:\.\d+)?) ms$/);if(ms)return ms[1]+tri(' мс',' ms',' 毫秒')[lang];
 }
 if(parent.id==='live-tokens'){
  const count=v.match(/^(\d+) TOKENS$/i);
  if(count)return tri('Событий токенов: ','Token events: ','词元事件：')[lang]+count[1];
 }
 if(parent.id==='health'){
  const status=code.match(/^health (ok|degraded|error|—)$/)?.[1];
  if(status)return status==='—'?tri('Контур: нет данных','Runtime: unknown','运行状态：未知')[lang]:tri('Контур: ','Runtime: ','运行状态：')[lang]+pick(status).toLocaleLowerCase(lang);
 }
 if(parent.id==='degraded-reason'&&code==='ready')return tri('Проверка допуска','Acceptance check','验收检查')[lang];
 if(parent.id==='wave-state'){
  const wave=v.match(/^WAVE (\d+\/\d+)$/i);if(wave)return tri('Волна ','Wave ','波动 ')[lang]+wave[1];
  const pulse=v.match(/^BREATHING (ON|OFF)(?: · (\d+)ms)?$/i);
  if(pulse)return tri('Дыхание','Breathing','呼吸灯')[lang]+' · '+pick(pulse[1].toLowerCase())+(pulse[2]?' · '+pulse[2]+tri(' мс',' ms',' 毫秒')[lang]:'');
 }
 const fixed=pick(code);return fixed?raw.replace(v,fixed):null;
}
