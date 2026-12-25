'use strict';
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync('app/foundation/console/operator.js', 'utf8');
const describeStart = source.indexOf('const helpOpen =');
const renderEnd = source.indexOf('async function refresh()');
const helperStart=source.indexOf('const statusCopies=');
const helperEnd=source.indexOf('const makeBadge=',helperStart);
assert(helperStart>=0&&helperEnd>helperStart);
assert(describeStart >= 0 && renderEnd > describeStart);

const els = {};
const $ = id => (els[id] ||= { dataset: {}, hidden: false, textContent: '', classList: { remove(){}, add(){} }, replaceChildren(...nodes){ this.children = nodes; }, value: 'all' });
const context = vm.createContext({
  $: $,
  document: {
    createElement: (tag) => ({ tag, dataset: {}, style: {}, append(...c){ this.children = c; } }),
  },
  URLSearchParams,
  labels: {},
  events: {},
  modes: { idle: 'Ожидание', bear_dialogue: 'Разговор' },
  statuses: { available: 'Готов' },
  components: {},
  label: (map, k, fb) => map[k] || fb || k || '',
  clock: () => '23:00:00',
  items: [],
  cursor: 0,
  stream: '',
  healthSignature: null,
});
vm.runInContext(source.slice(helperStart,helperEnd)+source.slice(describeStart, renderEnd), context);

context.render({
  stream: 's1',
  cursor: 2,
  gap: false,
  sampled_at: 1700000000,
  alert: null,
  non_critical_alert: { kind: 'child_complaint', seq: 1, level: 'non_critical' },
  mode: 'bear_dialogue',
  health: { runtime: 'ready', handset: 'up', audio: 'available', hid: 'active', lighting: 'available', lit_channels: 2 },
  items: [
    { cursor: 1, at: 1700000000, kind: 'support_notice', level: 'info', data: { kind: 'child_complaint', seq: 1 } },
  ],
});

assert.strictEqual(els['operator-alert'].dataset.active, 'false');
assert.strictEqual(els['operator-alert'].dataset.level, 'non_critical');
assert(els['operator-alert-title'].textContent.includes('Обращение'));
assert.strictEqual(els['operator-timeline'].children.length, 1);

els['operator-filter'].value = 'alerts';
context.renderItems();
assert.strictEqual(els['operator-timeline'].children.length, 1);
const notice = { cursor: 1, at: 1700000000, kind: 'support_notice', level: 'info', data: { kind: 'child_complaint', seq: 1 } };
const urgent = { cursor: 2, at: 1700000000, kind: 'alert_opened', level: 'info', data: { kind: 'urgent_safety', seq: 2 } };
context.render({ stream: 's1', cursor: 2, gap: false, alert: { kind: 'urgent_safety' },
  non_critical_alert: { kind: 'child_complaint' }, mode: 'bear_dialogue', health: {}, items: [notice, urgent, urgent] });
assert.strictEqual(els['operator-alert'].dataset.active, 'true');
assert.strictEqual(els['operator-alert'].dataset.level, 'urgent');
assert.strictEqual(els['operator-timeline'].children.length, 2);
assert(context.describe(notice)[0].includes('жалоба ребёнка'));
assert(context.describe(urgent)[0].includes('Сигнал безопасности'));
for (const kind of ['help_button','help_voice']) {
  context.render({stream:'s1',cursor:3,gap:false,alert:{kind},mode:'wellbeing_check',health:{},items:[]});
  assert.strictEqual(els['operator-alert'].dataset.active,'true');
  assert.strictEqual(els['operator-alert'].dataset.level,'provisional');
  assert.strictEqual(els['operator-alert-title'].textContent,kind==='help_button'?'Ребёнок нажал помощь':'Открыт раздел помощи');
  assert(!els['operator-alert-badge'].textContent.includes('СРОЧНЫЙ'));
}
context.render({stream:'s1',cursor:4,gap:false,alert:null,mode:'root_menu',health:{},items:[]});
assert.strictEqual(els['operator-alert'].dataset.active,'false');
assert.strictEqual(els['operator-alert'].dataset.level,'');
context.render({stream:'s1',cursor:5,gap:false,alert:null,non_critical_alert:{kind:'help_shared'},
  mode:'support_intake',health:{},items:[]});
assert.strictEqual(els['operator-alert'].dataset.level,'non_critical');
assert.match(els['operator-alert-title'].textContent,/заговорил/);
assert(!els['operator-alert-title'].textContent.includes('дискомфорт'));
// A locale translator may replace displayed text after the raw source is
// first painted. The next identical status must preserve this, not repeatedly
// announce or recreate an unchanged health/event row.
const last={stream:'s1',cursor:5,gap:false,alert:null,non_critical_alert:{kind:'help_shared'},mode:'support_intake',health:{},items:[]};
const healthRows=els['operator-health'].children,timeline=els['operator-timeline'].children;
els['operator-alert-title'].textContent='Translated fixture';
context.render(last);
assert.equal(els['operator-alert-title'].textContent,'Translated fixture');
assert.equal(els['operator-health'].children,healthRows);
assert.equal(els['operator-timeline'].children,timeline);
context.render({...last,alert:{kind:'urgent_safety'},non_critical_alert:null});
assert.match(els['operator-alert-title'].textContent,/Подойдите/);
console.log('console_operator_non_critical_regression: PASS');
