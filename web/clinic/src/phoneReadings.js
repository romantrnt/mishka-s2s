// Both the manual API (array) and the device frame (object) use logical IDs 0–17.
export function lightStatus(lights) {
  let known=0, on=0;
  for(let id=0;id<18;id++) {
    const value=lights?.[id];
    if(value===0||value===1){known++;on+=value;}
  }
  return {total:known===18?on:null, coverage:known===18?'complete':known?'partial':'unknown'};
}
export function displayedDevice(manual, frame) {
  const owns=manual.online&&manual.manual;
  const raw=owns?manual.handset:frame.handset;
  return {handset:raw==='up'||raw==='down'?raw:'unknown', lights:owns?manual.channels:frame.lights};
}
export function coverageLabel(coverage) {
  return coverage==='partial'?'Данные подсветки неполные':coverage==='unknown'?'Нет данных о подсветке':'';
}
