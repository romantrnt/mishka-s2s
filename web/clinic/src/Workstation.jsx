import {journalTime} from './journalTime.js';
import {lightStatus} from './phoneReadings.js';
import {CADDiagram,OwnershipStatus,useManualStatus} from './ManualDesk.jsx';
import React,{useEffect,useRef,useState}from'react';import{tr as t,localeNow}from'./locale.js';
export function MetaParts({text=''}){return <span className="meta-run">{String(text).split(/(?:\s+[·•]\s+|\n)/u).map((s,i)=><span key={i}>{s}</span>)}</span>}
const time=at=>journalTime(at,'precise');
function Value({label,value}){return <div><dt>{t(label)}</dt><dd>{value==null?'—':t(String(value))}</dd></div>}
export function VisitInstrument({items}){const manual=useManualStatus(),stale=document.querySelector('#operator-status-bar')?.dataset.stale!=='false',last=stale?null:items.findLast(i=>i.keyId!=null);const important=stale||!items.length?[]:[...document.querySelectorAll('#operator-significant-list li')].sort((a,b)=>(b.dataset.level==='urgent')-(a.dataset.level==='urgent')||Number(b.dataset.sequence)-Number(a.dataset.sequence)).slice(0,2);const health={};for(const e of document.querySelectorAll('#operator-health [data-clinic-health]'))health[e.dataset.clinicHealth]=e.dataset.clinicValue;
const readings=stale?{}:{...health};
const capLights=manual.online?manual.channels:null,rawHandset=manual.online?manual.handset:null;
// The page's live status strip uses this physical summary. Use the same
// known position here, falling back only when that source has no position.
const place=stale?null:health['Трубка'];
const summaryPosition=place==='Поднята'?'up':['Положена','Опущена','Проверьте контакт','Ожидание снятия'].includes(place)?'down':null;
const actualPosition=summaryPosition||(['up','down'].includes(rawHandset)?rawHandset:'unknown');
if(manual.online){
  const n=lightStatus(capLights).total;
  readings['Задано каналов']=n==null?null:n+' из 18';
  if(!summaryPosition&&actualPosition!=='unknown')readings['Трубка']=actualPosition==='up'?'Поднята':'Положена';
}
return <aside className="instrument-surface" aria-labelledby="instrument-h"><header><h2 id="instrument-h">{t('Телефон')}</h2><a href={document.querySelector('.nav-tabs a:not([aria-current])')?.href||'/console'} aria-label={t('Открыть телефон')} title={t('Открыть телефон')}><svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M5 15 15 5M5 5h10v10"/></svg></a></header><div className="instrument-plate"><CADDiagram mini lights={capLights} keyId={last?.keyId} handset={actualPosition}/></div><OwnershipStatus snap={manual}/><div className="device-last"><span>{t('Последнее действие кнопки')}</span>{last?<div><kbd>{last.keyId}</kbd><b>{t(last.state)}</b><time dateTime={last.at}>{time(last.at)}</time></div>:<b>{t(stale?'Нет свежих данных':'Нет событий кнопок')}</b>}</div><dl className="instrument-readings">{['Трубка','Контур','Подсветка','Задано каналов'].map(k=><Value key={k} label={k} value={readings[k]}/>)}</dl>{important.length>0&&<section className="instrument-signals"><h3>{t('Значимые фразы')}</h3>{important.map((e,i)=><button type="button" className="source-quote" data-level={e.dataset.level} key={e.dataset.sequence||i} onClick={()=>e.querySelector('.operator-significant-jump')?.click()} title={t('Показать в ленте')}><span className="source-priority">{t(e.dataset.level==='urgent'?'Срочный сигнал':'Обращение')}</span><time dateTime={e.querySelector('time')?.dateTime}>{e.querySelector('time')?.textContent}</time><span className="source-words" translate="no" dir="auto">{e.querySelector('.operator-significant-quote')?.textContent}</span><svg aria-hidden="true" viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor"><path d="M3 8h9m-4-4 4 4-4 4"/></svg></button>)}</section>}<p className="instrument-venue"><MetaParts text={document.querySelector('#operator-venue-badge')?.textContent||''}/></p></aside>}
export function ParameterInspector(){const [v,set]=useState(0),[key,K]=useState(''),host=useRef(null);useEffect(()=>{const e=document.getElementById('operator-settings-fields');if(!e)return;let raf=0;const paint=()=>{if(!raf)raf=requestAnimationFrame(()=>{raf=0;set(n=>n+1)})},onField=evt=>{const row=evt.target.closest('.operator-setting');if(row){K(row.dataset.clinicKey);paint()}};const ob=new MutationObserver(paint);ob.observe(e,{childList:true,subtree:true,characterData:true,attributes:true,attributeFilter:['data-category-hidden','data-find-hidden','data-modified']});for(const ev of ['focusin','click','input','change'])e.addEventListener(ev,onField);window.addEventListener('clinic-preferences',paint);paint();return()=>{ob.disconnect();cancelAnimationFrame(raf);for(const ev of ['focusin','click','input','change'])e.removeEventListener(ev,onField);window.removeEventListener('clinic-preferences',paint)}},[]);const rows=[...document.querySelectorAll('#operator-settings-fields .operator-setting')].filter(e=>!e.closest('[data-category-hidden],[data-find-hidden]'));const row=rows.find(e=>e.dataset.clinicKey===key)||rows[0],p=row?._clinicParam;useEffect(()=>{for(const r of document.querySelectorAll('#operator-settings-fields .operator-setting'))r.toggleAttribute('data-inspected',r===row)},[row,v]);if(!p)return null;
const field=row.querySelector('input,select'),modified=row.dataset.modified==='true';
const val=x=>{
  if(x==null||x==='')return '—';
  if(typeof x==='boolean')return t(x?'Да':'Нет');
  if(field?.tagName==='SELECT'){
    const option=Array.from(field.options).find(o=>o.value===String(x));if(option)return t(option.textContent);
  }
  return String(x)+(p.unit?' '+t(p.unit):'');
};
const draft=field?.type==='checkbox'?field.checked:field?.value;
return <section className="inspector-inner" ref={host}><header><span>{t('Выбранный параметр')}</span><h2>{t(p.label)}</h2></header>{p.description&&<p>{t(p.description)}</p>}<dl className="instrument-readings"><Value label="Статус" value={row.querySelector('.operator-setting-state')?.textContent||'Неизвестно'}/>{modified&&<Value label="Черновик" value={val(draft)}/>}<Value label="Задано на сервере" value={val(p.value)}/>{p.supported&&<Value label="Применяется" value={p.applies||'Неизвестно'}/>}<Value label="На телефоне" value={p.applied!=null?val(p.applied):t('Не подтверждено')}/>{Number.isFinite(p.min)&&Number.isFinite(p.max)&&<Value label="Диапазон" value={val(p.min)+' – '+val(p.max)}/>}<Value label="По умолчанию" value={val(p.preset)}/></dl>{!p.supported&&p.reason&&<p className="inspector-reason">{t(p.reason)}</p>}</section>}
