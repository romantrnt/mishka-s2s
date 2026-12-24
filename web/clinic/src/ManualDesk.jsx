import React,{useEffect,useRef,useState,useSyncExternalStore} from'react';
import {tr as t} from './locale.js';
import {Figure} from './Figures.jsx';
import OUT from '../../../app/foundation/console/cad-outline.json';
const ROLES=['Цифра','Заливка','Цифра','Заливка','Эмблема Мишки','Компенсация','Заливка','Цифра','Цифра','Заливка','Заливка','Цифра','Цифра','Заливка','Заливка','Цифра','Компенсация','Эмблема погоды'];
import {KeyArtwork,keyArtwork,keyInk,channelKey} from './KeyArtwork.jsx';
const ids=Array.from({length:18},(_,i)=>channelKey[i]);
const api='/stand/operator/manual';
export function CADDiagram({lights={},keyId,handset='unknown',activeChannel=null,mini=false}){
 const up=handset==='up', prior=useRef(handset),[movement,move]=useState(null);
 useEffect(()=>{const was=prior.current;prior.current=handset;if(was===handset||![was,handset].every(k=>k==='up'||k==='down')){move(null);return}move(handset);const id=setTimeout(()=>move(null),850);return()=>clearTimeout(id)},[handset]);
 return <svg className={'cad-diagram key-map '+(mini?'cad-mini':'')} viewBox="-69 -100 237 128" role="img" aria-label={t('Схема кнопок телефона')} data-last-key={keyId??''} data-handset={handset}><g className="reference-paw" strokeLinejoin="round" fillRule="evenodd"><path className="cad-bed" d={OUT.paths.bed}/>{[1,2,3,4,5,6,7].map(i=><KeyArtwork key={i} keyId={i} className="mapped-key" outline={OUT.paths['key'+i]} lights={lights} activeChannel={activeChannel} selected={keyId===i}/>)}</g><g className="receiver-module" transform="translate(113 -33) scale(.5)"><g className="receiver-motion" style={{transform:'translateY('+(handset==='unknown'?-6:up?-32:9)+'px)'}}><path className="cad-handset" data-unknown={handset==='unknown'} transform="translate(.66 109.1)" d={OUT.paths.receiver}/></g>{movement&&<g className="receiver-arrow" transform={movement==='up'?'translate(0 11)':'translate(0 -29) rotate(180)'}><path d="M0 10V-13m-8 8 8-8 8 8" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"/></g>}</g></svg>
}
const empty=Object.freeze({online:false,writable:false,speech:false,channels:null,handset:'unknown',revision:'',visit:'',phase:'',reason:'Нет свежих данных'});
const phaseLabels={idle:'',accepted:'Команда принята',generating:'Синтез речи',playing:'Передача звука',completed:'Передача звука завершена',refused:'Команда не принята',interrupted:'Реплика прервана',error:'Воспроизведение не подтверждено',cancelled:'Реплика прервана',failed:'Воспроизведение не подтверждено'};
const reasons={
 voice_unavailable:'Голос недоступен в текущем режиме.',
 handset_down:'Поднимите трубку телефона.',
 not_dialogue:'Откройте обычный разговор с Мишкой.',
 not_bear_dialogue:'Откройте обычный разговор с Мишкой.',
 protection_active:'Сейчас действует важный сценарий.',
 protected_dialogue:'Сейчас действует важный сценарий.',
 protected_state:'Сейчас действует важный сценарий.',
 active_alert:'Сначала завершите обращение за помощью.',
 safety_active:'Сначала завершите обращение за помощью.',
 canonical_audio:'Дождитесь окончания служебной реплики.',
 audio_owned:'Дождитесь окончания служебной реплики.',
 validator_unavailable:'Проверка реплики недоступна.',
 validation_unavailable:'Проверка реплики недоступна.',
 speech_not_approved:'Реплика не прошла проверку безопасности.',
 invalid_text:'Введите текст от 1 до 280 символов без служебных знаков.',
 state_changed:'Состояние изменилось. Проверьте устройство.',
 revision_conflict:'Состояние изменилось. Проверьте устройство.',
 receipt_conflict:'Состояние изменилось. Проверьте устройство.',
 command_in_progress:'Предыдущая команда обрабатывается.',
 too_many_commands:'Слишком много команд. Повторите немного позже.',
 lighting_owner:'Подсветка уже принадлежит другому сценарию.',
 lighting_busy:'Подсветка занята. Повторите немного позже.',
 invalid_channel:'Канал подсветки недоступен.',
 playback_failed:'Не удалось воспроизвести реплику.',
 playback_unconfirmed:'Сервер не подтвердил передачу звука.',
 playback_error:'Не удалось воспроизвести реплику.',
 synthesis_failed:'Не удалось синтезировать реплику.',
 synthesis_error:'Не удалось синтезировать реплику.',
 timeout:'Время ожидания истекло.',
 owner_changed:'Сеанс изменился. Реплика прервана.',
 cancelled:'Реплика прервана.'
};
function phaseOf(s){return s.speech_phase||s.speech_receipt?.status||({Генерация:'generating',Озвучено:'completed','Команда не принята':'error'})[s.phase]||'idle'}
function speaking(s){return typeof s.speech_active==='boolean'?s.speech_active:['accepted','generating','playing'].includes(phaseOf(s))}
function speechLabel(s){return phaseLabels[phaseOf(s)]??s.phase??''}
function reasonLabel(code){return reasons[code]||''}
function unavailableVoice(s){if(!s.online)return 'Нет свежих данных';if(!s.writable)return s.reason||'Управление недоступно';return reasonLabel(s.speech_reason)||(s.handset==='down'?'Поднимите трубку телефона.':'Голос доступен во время разговора с поднятой трубкой.')}
const listeners=new Set();
let snapshot={snap:empty,busy:false,busyAction:null,error:null}, generation=0, pending=false, loadToken=null, interval=null;
const publish=next=>{snapshot=next;for(const listener of listeners)listener()};
function invalidate(){generation++;loadToken=null}
async function load(){
 if(pending||loadToken)return;
 const token={id:++generation};loadToken=token;
 try{
  const r=await fetch(api,{credentials:'same-origin',cache:'no-store',signal:AbortSignal.timeout(3500)});
  if(!r.ok)throw Error('http');
  const next=await r.json();
  if(!pending&&generation===token.id&&listeners.size)publish({...snapshot,snap:next});
 }catch{if(!pending&&generation===token.id&&listeners.size)publish({...snapshot,snap:empty})}
 finally{if(loadToken===token)loadToken=null}
}
function whenVisible(){if(!document.hidden)load()}
function subscribe(listener){
 listeners.add(listener);
 if(listeners.size===1){load();interval=setInterval(whenVisible,1200);window.addEventListener('review-update',whenVisible);document.addEventListener('visibilitychange',whenVisible)}
 return()=>{listeners.delete(listener);if(!listeners.size){clearInterval(interval);interval=null;window.removeEventListener('review-update',whenVisible);document.removeEventListener('visibilitychange',whenVisible);invalidate();snapshot={snap:empty,busy:false,busyAction:null,error:null}}}
}
export function useManualStatus(){return useSyncExternalStore(subscribe,()=>snapshot).snap}
function useManual(){return {...useSyncExternalStore(subscribe,()=>snapshot),act}}
function httpError(status,code){return reasonLabel(code)||({401:'Войдите как оператор.',403:'Нет разрешения на управление.',409:'Состояние изменилось. Проверьте устройство.',422:'Команда не принята',429:'Слишком много команд. Повторите немного позже.',503:'Управление недоступно'})[status]||'Команда не принята'}
async function act(payload){
 const s=snapshot.snap;
 if(pending||!s.writable||payload.action==='say'&&!s.speech)return false;
 pending=true;invalidate();publish({...snapshot,busy:true,busyAction:payload.action,error:null});
 try{
  const requestId=crypto.randomUUID();
  const r=await fetch(api,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Operator-CSRF':s.csrf,'If-Match':'"'+s.revision+'"'},body:JSON.stringify({...payload,visit:s.visit,request_id:requestId}),signal:AbortSignal.timeout(payload.action==='say'?15000:10000)});
  const next=await r.json().catch(()=>({}));
  if(!r.ok){publish({...snapshot,error:{action:payload.action,message:httpError(r.status,next.error)}});return false}
  if(!next.visit)throw Error('invalid_response');
  if(listeners.size)publish({...snapshot,snap:next});
  return true
 }catch{
  if(listeners.size)publish({...snapshot,error:{action:payload.action,message:'Связь потеряна. Проверьте результат команды.'}});
  return false
 }finally{pending=false;if(listeners.size){publish({...snapshot,busy:false,busyAction:null});load()}}
}
export function OwnershipStatus({snap:s}){
 if(!s.online||!s.manual&&!speaking(s))return null;
 return <div className="manual-ownership" role="status" aria-live="polite">
  {s.manual&&<span data-owner="light">{t('Подсветка: ручное управление')}</span>}
  {speaking(s)&&<span data-owner="speech">{t('Голос: оператор')}{speechLabel(s)&&<small title={t('Состояние передачи звука на сервере. Слышимость не измеряется.')}>{t(speechLabel(s))}</small>}</span>}
 </div>
}
function Warn(){return <svg className="manual-warning" aria-hidden="true" viewBox="0 0 22 22"><path d="M10 3q1-2 2 0l8 14.5q1 2-1 2H3q-2 0-1-2Z" fill="#f2bb3c" stroke="#674509" strokeWidth="1.1"/><path d="M11 7.5v5m0 2.6v.4" fill="none" stroke="#322608" strokeWidth="1.9" strokeLinecap="round"/></svg>}
function usePref(){const[,set]=useState(0);useEffect(()=>{const h=()=>set(i=>i+1);window.addEventListener('clinic-preferences',h);return()=>window.removeEventListener('clinic-preferences',h)},[])}
export function ManualDesk(){
 usePref();const {snap:s,busy,busyAction,error,act}=useManual(),[focus,F]=useState(null),[text,W]=useState('');useEffect(()=>{W('');F(null)},[s.visit]);const count=s.channels?.filter(v=>v===1).length;
const receiptText=({queued:'Запись USB в очереди',host_written:'Команда записана в USB',not_written:'Не записано в USB',superseded:'Команда заменена',accepted_unconfirmed:'Команда принята, запись USB не подтверждена'})[s.light_receipt?.status];
const wire=Array.isArray(s.wire_channels)&&s.wire_channels.length===18&&s.wire_channels.every(v=>Number.isInteger(v)&&v>=0&&v<=2)?s.wire_channels.filter(v=>v!==0).length:null;
 return <section className="manual-desk"><div className="manual-sheet"><header className="circuit-head"><div><h1>{t('Подсветка телефона')}</h1><p>{t(!s.online?'Нет свежих данных':s.manual?'Ручной свет':'Свет сценария')}</p></div><div className="manual-tally"><b>{s.channels?count+' / 18':'—'}</b><span>{t('каналов включено по команде')}</span></div></header>
 <div className="manual-grid" aria-label={t('Каналы подсветки')}>{ROLES.map((role,i)=>{const on=s.channels?.[i]===1;return <button key={i} className="manual-cell" type="button" disabled={!s.writable||busy} aria-pressed={on} aria-label={i+' '+t(role)+', '+t('Кнопка')+' '+ids[i]} data-channel={i} data-artwork="owner" style={{'--channel-tone':keyArtwork[ids[i]].color,'--channel-ink':keyInk(ids[i])}} title={Number.isInteger(s.wire_channels?.[i])?t('Последняя USB-запись')+': '+s.wire_channels[i]:undefined} onFocus={()=>F(i)} onPointerEnter={()=>F(i)} onClick={()=>act({action:'light',channel:i,on:!on})}><b>{i}</b><span>{t(role)}</span><small>{!s.channels?'—':t(on?'Вкл.':'Выкл.')}</small></button>})}</div>
 <div className="manual-tools"><button type="button" disabled={!s.writable||busy} onClick={()=>act({action:'blackout'})}>{t('Выключить все')}</button><button type="button" disabled={!s.writable||!s.manual||busy} onClick={()=>act({action:'release'})}>{t('Вернуть сценарию')}</button></div>{(receiptText||wire!=null)&&<p className="manual-receipt" role="status" aria-live="polite"><span>{receiptText?t(receiptText):null}</span>{wire!=null&&<span className="wire-tally" title={t('Запись хоста не подтверждает свечение диодов.')}>{t('Последняя USB-запись')}: {wire}/18</span>}</p>}{!s.writable&&<p role="status">{t(s.reason||'Управление недоступно')}</p>}{error&&error.action!=='say'&&<p className="manual-error" role="alert">{t(error.message)}</p>}</div>
 <aside className="manual-instrument"><header><h2>{t('Схема кнопок телефона')}</h2><OwnershipStatus snap={s}/></header><div className="manual-model"><CADDiagram lights={s.channels||{}} handset={s.handset} activeChannel={focus}/></div><footer><span>{focus==null?t('Заданная подсветка'):t(ROLES[focus])}</span>{focus!=null&&<strong>{t('Канал')} {focus}<span>{t('Кнопка')} {ids[focus]}</span></strong>}</footer>{[5,16].includes(focus)&&<p className="manual-map-note">{t('Положение компенсационного светодиода показано условно.')}</p>}</aside>
 <form className="manual-speech" onSubmit={async e=>{e.preventDefault();if(!text.trim()||!s.speech||busy)return;const ok=await act({action:'say',text:text.trim()});if(ok)W('')}}><Figure kind="doctor"/><header><h2>{t('Голос Мишки')}</h2><span className="speech-state" data-phase={phaseOf(s)} title={t('Состояние передачи звука на сервере. Слышимость не измеряется.')} aria-live="polite">{t(busyAction==='say'?'Проверка реплики':speechLabel(s))}</span></header>
 <div className="voice-boundary"><p className="speak-caution" id="operator-voice-warning"><Warn/>{t('Прервёт текущую реплику. Текст прозвучит голосом Мишки.')}</p><div className="operator-input"><textarea maxLength={280} rows={2} aria-describedby="operator-voice-warning" aria-label={t('Текст для Мишки')} placeholder={t('Что сказать ребёнку?')} value={text} onChange={e=>W(e.target.value)} disabled={!s.speech||busy}/><button type="submit" disabled={!s.speech||busy||!text.trim()}>{t('Произнести')}</button></div>
 {error?.action==='say'&&<p className="manual-error" role="alert">{t(error.message)}</p>}
 {!error&&['refused','interrupted','error','failed','cancelled'].includes(phaseOf(s))&&reasonLabel(s.speech_receipt?.reason||s.speech_reason)&&<p className="manual-error" role="status">{t(reasonLabel(s.speech_receipt?.reason||s.speech_reason))}</p>}
 {!s.speech&&!speaking(s)&&<p className="voice-unavailable" role="status">{t(unavailableVoice(s))}</p>}</div></form></section>}
