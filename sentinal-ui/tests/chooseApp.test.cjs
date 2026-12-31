const test = require('node:test');
const assert = require('node:assert');
const { chooseApp } = require('../electron/backend-paths.cjs');

test('launching opens the listening console', () => {
  assert.equal(chooseApp({ isPackaged: false, hasConsole: true }), 'console');
  assert.equal(chooseApp({ isPackaged: true, hasConsole: true }), 'console');
});

test('the companion opens only when asked for, or when there is no console to start', () => {
  assert.equal(chooseApp({ requested: 'companion', isPackaged: false, hasConsole: true }), 'companion');
  assert.equal(chooseApp({ isPackaged: true, hasConsole: false }), 'companion');
});
