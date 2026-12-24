'use strict';
// Exercise the diagnostic renderer directly; never acquire a physical output.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
for(const edition of ['','classic/']){
const src=fs.readFileSync('app/foundation/console/'+edition+'console.js','utf8');
const body=src.slice(src.indexOf('function renderLightingElements('),src.indexOf('function renderAudioStatus('));
const grid={nodes:[],replaceChildren(){this.nodes=[]},append(cell){this.nodes.push(cell)}},header={};
const ctx={LIGHTING_ELEMENT_IDS:Array.from({length:18},(_,i)=>i),$:id=>id==='led-elements'?grid:header,document:{createElement:()=>({})},elementKind:()=> 'digit',current:{lighting_wave:{active:true,stage:2,total_stages:7}}};
vm.runInNewContext(body,ctx);
const render=ctx.renderLightingElements,field=i=>grid.nodes[i].className;
render(Array(18).fill(1));assert(grid.nodes.every(e=>e.className==='led-element on'));assert.equal(header.textContent,'WAVE 2/7');
const refs=grid.nodes.slice();render(Array(18).fill(1));assert(grid.nodes.every((e,i)=>e===refs[i]));
render(null);assert.equal(grid.nodes.length,18);assert(grid.nodes.every(e=>e.className==='led-element unknown'));assert.equal(header.textContent,'UNKNOWN');
render({0:1,1:0,2:2});assert.equal(field(0),'led-element on');assert.equal(field(1),'led-element off');assert.equal(field(2),'led-element unknown');assert.equal(field(17),'led-element unknown');
render({});assert.equal(header.textContent,'UNKNOWN');ctx.current={};render(Array(18).fill(0));assert.equal(header.textContent,'LIGHTS OFF');
assert(src.includes('renderLightingElements(null);\n    window.mishkaPhoneConnection?.(false);'));
console.log(edition||'new', 'PASS: 18 independent displayed states, incomplete and lost snapshots, cached cells, stale wave cleared, recovery.');
}
