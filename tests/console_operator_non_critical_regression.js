'use strict';
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync('app/foundation/console/operator.js', 'utf8');
const describeStart = source.indexOf('function describe(item)');
const renderEnd = source.indexOf('async function refresh()');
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
});
vm.runInContext(source.slice(describeStart, renderEnd), context);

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
assert(els['operator-alert-title'].textContent.includes('Тихий сигнал'));
assert.strictEqual(els['operator-timeline'].children.length, 1);

els['operator-filter'].value = 'alerts';
context.renderItems();
assert.strictEqual(els['operator-timeline'].children.length, 1);
console.log('console_operator_non_critical_regression: PASS');
