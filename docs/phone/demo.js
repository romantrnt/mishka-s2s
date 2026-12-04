const $ = id => document.getElementById(id);
const channels = {1:[14,15],2:[13,12],3:[10,11],4:[9,8],5:[6,7],6:[3,2,4,5],7:[1,0,17,16]};
const lighting = Object.fromEntries(Array.from({length:18},(_,id)=>[id,1]));
const pressed = new Set();
let model = null, up = false;
const announce = message => {$('action-status').textContent=message;};

function render() {
  model?.update({devices:{handset:{state:up?'up':'down'},lighting,buttons:[]}},pressed);
  const active=[];
  for(const [id,elements] of Object.entries(channels)) {
    const lit=elements.every(element=>lighting[element]===1);
    document.querySelector(`[data-key="${id}"]`).setAttribute('aria-pressed',String(lit));
    if(lit)active.push(id);
  }
  const all=Object.values(lighting).every(value=>value===1);
  const off=Object.values(lighting).every(value=>value===0);
  const digits=Object.entries(channels).every(([,elements])=>elements.every((element,index)=>lighting[element]===Number(index===1)));
  for(const button of document.querySelectorAll('[data-preset]'))button.setAttribute('aria-pressed',String({all,off,digits}[button.dataset.preset]));
  $('light-status').textContent=all?'Подсветка: все 7 кнопок.':off?'Подсветка выключена.':digits?'Включены только цифры.':`Включены кнопки: ${active.join(', ') || 'нет'}.`;
  $('handset').textContent=up?'Положить трубку':'Поднять трубку';
  $('handset').setAttribute('aria-pressed',String(up));
  $('handset-status').textContent=up?'Трубка поднята. Звук в превью не воспроизводится.':'Трубка лежит на телефоне.';
}
function toggleKey(id) {
  const elements=channels[id], value=Number(!elements.every(element=>lighting[element]===1));
  for(const element of elements)lighting[element]=value;
  render();announce(`Кнопка ${id}: подсветка ${value?'включена':'выключена'}.`);
}
function toggleHandset() {up=!up;render();announce($('handset-status').textContent);}

for(const button of document.querySelectorAll('[data-key]'))button.addEventListener('click',()=>toggleKey(Number(button.dataset.key)));
for(const button of document.querySelectorAll('[data-preset]'))button.addEventListener('click',()=>{
  for(const elements of Object.values(channels))for(const [index,element] of elements.entries())lighting[element]=Number(button.dataset.preset==='all'||button.dataset.preset==='digits'&&index===1);
  render();announce($('light-status').textContent);
});
$('handset').addEventListener('click',toggleHandset);
$('lighting-controls').disabled=false;

function updateView() {
  const rotationX=Number($('rotation-x').value),rotationY=Number($('rotation-y').value),zoom=Number($('zoom').value);
  $('rotation-x-value').value=`${rotationX}°`;$('rotation-y-value').value=`${rotationY}°`;$('zoom-value').value=`${zoom}%`;
  model?.setView({rotationX:rotationX*Math.PI/180,rotationY:rotationY*Math.PI/180,zoom:zoom/100});
}
for(const id of ['rotation-x','rotation-y','zoom'])$(id).addEventListener('input',updateView);
$('reset-view').addEventListener('click',()=>{
  $('rotation-x').value=0;$('rotation-y').value=0;$('zoom').value=100;
  model?.resetView();updateView();announce('Исходный ракурс восстановлен.');
});
function showFailure(message) {
  model?.destroy();model=null;pressed.clear();
  $('phone-stage').setAttribute('aria-busy','false');
  const notice=$('stage-message');notice.hidden=false;notice.dataset.error='true';
  notice.replaceChildren();
  const text=document.createElement('p');text.textContent=message+' Подсветку и положение трубки можно изучить с помощью кнопок ниже.';
  const retry=document.createElement('button');retry.type='button';retry.textContent='Обновить страницу';retry.addEventListener('click',()=>location.reload());
  notice.append(text,retry);
  for(const control of document.querySelectorAll('[data-view]'))control.disabled=true;
  announce(message);
}
try {
  const {createPhoneModel}=await import('../../app/foundation/console/phone-model.js');
  model=createPhoneModel($('phone-stage'),{
    press(id){pressed.add(id);render();return true;},
    release(id,cancelled){pressed.delete(id);if(!cancelled)toggleKey(id);else render();},
    handset:toggleHandset,project(){},
    onFailure(){showFailure('Браузер потерял доступ к 3D.');},
  });
  $('phone-stage').setAttribute('aria-busy','false');$('stage-message').hidden=true;
  for(const control of document.querySelectorAll('[data-view]'))control.disabled=false;
  render();announce('3D-модель готова.');
} catch {
  $('phone-stage').querySelector('canvas')?.remove();
  showFailure('Не удалось показать 3D-модель. Проверь поддержку WebGL и доступ к файлам проекта.');
}
render();
window.addEventListener('pagehide',()=>{model?.destroy();model=null;});
window.addEventListener('pageshow',event=>{if(event.persisted)location.reload();});
