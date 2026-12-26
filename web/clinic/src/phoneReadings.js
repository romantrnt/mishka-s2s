// Both the manual API (array) and the device frame (object) use logical IDs 0–17.
export function lightStatus(lights) {
  let known=0, on=0;
  for(let id=0;id<18;id++) {
    const value=lights?.[id];
    if(value===0||value===1){known++;on+=value;}
  }
  return {total:known===18?on:null, coverage:known===18?'complete':known?'partial':'unknown'};
}
const orderValid=p=>p&&/^[a-f0-9]{16}$/.test(p.instance_id||'')&&Number.isSafeInteger(p.revision)&&p.revision>=0;
export function currentManualFrame(manual,frame){
  if(!manual.online||!manual.manual)return false;
  if(!frame.ordered&&!manual.panel_order)return true; // legacy peer
  const a=manual.panel_order,b=frame.order;
  return frame.ordered&&frame.lightingStatus==='commanded'&&orderValid(a)&&orderValid(b)&&a.instance_id===b.instance_id&&a.revision>=b.revision;
}
export function displayedDevice(manual, frame) {
  const owns=currentManualFrame(manual,frame);
  // The actual HID observation (not a canonical manual GET hook) is the
  // device pose, and a writer fault masks the old manual targets immediately.
  const raw=frame.ordered?frame.handset:owns?manual.handset:frame.handset;
  return {handset:raw==='up'||raw==='down'?raw:'unknown', lights:owns?manual.channels:frame.lights};
}
export function coverageLabel(coverage) {
  return coverage==='partial'?'Данные подсветки неполные':coverage==='unknown'?'Нет данных о подсветке':'';
}
