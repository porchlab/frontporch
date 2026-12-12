const test = require('node:test');
const assert = require('node:assert/strict');
const {runtime, ui} = require('./harness.cjs');
const {Demo} = runtime();

test('switching to a preset excludes partial custom dates from native validation in both apps', () => {
  const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
  const {parseHTML} = require('linkedom');
  const html = `<form class="call-log-filters"><select name="period"><option value="custom">Custom</option><option value="14d">Last 14 days</option></select><input type="date" name="start"><input type="date" name="end"></form>`;
  const portalListeners = {};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../directory/static/directory/portal.js'), 'utf8'), {
    document:{addEventListener(name, handler) {portalListeners[name] = handler;}},
  });
  for (const change of [portalListeners.change, ui().listeners.change]) {
    const {document} = parseHTML(html), field = document.querySelector('select');
    field.querySelector('[value="14d"]').selected = true;
    change({target:field});
    assert(Array.from(document.querySelectorAll('input')).every(input => input.disabled));
    field.querySelector('[value="custom"]').selected = true;
    change({target:field});
    assert(Array.from(document.querySelectorAll('input')).every(input => !input.disabled));
  }
});

test('call periods use family calendar days, including month/year boundaries and leap years', () => {
  const data = Demo.seed();
  data.timezone = 'America/New_York';
  for (const [instant, period, start, end] of [
    ['2026-01-02T02:00:00Z', undefined, '2025-12-19', '2026-01-01'],
    ['2026-01-02T02:00:00Z', 'today', '2026-01-01', '2026-01-01'],
    ['2026-01-02T02:00:00Z', 'yesterday', '2025-12-31', '2025-12-31'],
    ['2026-03-09T12:00:00Z', '7d', '2026-03-03', '2026-03-09'],
    ['2026-03-09T12:00:00Z', '30d', '2026-02-08', '2026-03-09'],
    ['2026-03-09T12:00:00Z', 'month', '2026-03-01', '2026-03-09'],
    ['2024-03-01T12:00:00Z', 'last_month', '2024-02-01', '2024-02-29'],
    ['2026-01-01T12:00:00Z', 'last_month', '2025-12-01', '2025-12-31'],
    ['2026-01-01T12:00:00Z', 'all', '', ''],
  ]) {
    const range = Demo.callLogFilters(data, {period}, Date.parse(instant));
    assert.deepEqual([range.period, range.start, range.end], [period || '14d', start, end]);
  }
  data.timezone = 'Pacific/Auckland';
  assert.equal(Demo.callLogFilters(data, {period:'today'}, Date.parse('2026-01-01T12:00:00Z')).start, '2026-01-02');
});

test('two-week view crosses DST correctly, while all history still enforces retention', () => {
  const data = Demo.seed(), now = Date.parse('2026-11-02T02:00:00Z');
  data.timezone = 'America/New_York';
  const sample = data.callHistory[0];
  data.callHistory = [
    ['before', '2026-10-19T03:59:59Z'],
    ['first', '2026-10-19T04:00:00Z'],
    ['dst', '2026-11-01T06:30:00Z'],
    ['next-day', '2026-11-02T05:00:00Z'],
    ['expired', '2026-07-01T12:00:00Z'],
  ].map(([id, startedAt]) => ({...sample, id, startedAt}));
  assert.deepEqual(Array.from(Demo.callHistory(data, {}, now), call => call.id), ['dst', 'first']);
  assert.equal(Demo.callHistory(data, {period:'all'}, now).length, 4);
  assert.equal(Demo.callHistory(data, {start:'2026-10-18', end:'2026-10-18'}, now)[0].id, 'before');
  for (const params of [{start:'2026-02-30'}, {start:'2026-11-02', end:'2026-11-01'}, {end:'9999-12-31'}, {period:'unknown'}]) {
    assert.throws(() => Demo.callHistory(data, params, now));
  }
});

test('preset submission, custom date errors and clear filters keep the default visible', async () => {
  const {run, listeners} = ui();
  assert.match(run('callLogPage()'), /value="14d" selected/);
  const form = {dataset:{form:'call-log'}, closest() {return this;}, values:{period:'custom', start:'2026-12-02', end:'2026-12-01'}};
  await listeners.submit({target:form, preventDefault() {}});
  assert.match(run('callLogPage()'), /Choose an end date/);
  form.values = {period:'30d', start:'invalid', end:'invalid'};
  await listeners.submit({target:form, preventDefault() {}});
  assert.match(run('callLogPage()'), /value="30d" selected/);
  assert.doesNotMatch(run('callLogPage()'), /Enter a valid date/);
  const button = {dataset:{action:'call-clear'}};
  await listeners.click({target:{closest(selector) {return selector === '[data-action]' ? button : null;}}, preventDefault() {}});
  assert.match(run('callLogPage()'), /value="14d" selected/);
  assert.equal(run('callPage'), 1);
});
