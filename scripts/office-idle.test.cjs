const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(__dirname + '/office-idle.js', 'utf8');

function editor(search = '') {
  let now = 0, tick;
  const listeners = {}, banners = [];
  vm.runInNewContext(source, {
    URLSearchParams, location: {search}, Date: {now: () => now},
    setInterval: fn => {tick = fn;},
    document: {
      currentScript: {dataset: {idleSeconds: '1800', warningSeconds: '120'}},
      createElement: () => ({style: {}, setAttribute() {}}),
      body: {append: item => banners.push(item)},
      addEventListener: (name, fn) => {listeners[name] = fn;},
    },
  });
  return {banners, advance: ms => {now += ms; tick?.();},
    activity: (trusted = true) => listeners.keydown?.({isTrusted: trusted})};
}

test('warns two minutes before the 30-minute idle deadline', () => {
  const e = editor();
  e.advance(27 * 60000);
  assert.equal(e.banners[0].style.display, 'none');
  e.advance(60000);
  assert.equal(e.banners[0].style.display, 'block');
  assert.match(e.banners[0].textContent, /120 秒/);
  e.advance(120000);
  assert.match(e.banners[0].textContent, /已達閒置期限/);
});
test('real editing dismisses the warning and starts a fresh idle period', () => {
  const e = editor(); e.advance(28 * 60000); e.activity();
  assert.equal(e.banners[0].style.display, 'none');
  e.advance(27 * 60000);
  assert.equal(e.banners[0].style.display, 'none');
});
test('synthetic activity cannot hide warning; view-only embeds are excluded', () => {
  const e = editor(); e.advance(28 * 60000); e.activity(false);
  assert.equal(e.banners[0].style.display, 'block');
  assert.equal(editor('?mode=view').banners.length, 0);
});
