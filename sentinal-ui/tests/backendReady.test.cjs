const test = require('node:test');
const assert = require('node:assert/strict');
const { waitForBackend } = require('../electron/backend-ready.cjs');

const delay = async () => {};

test('keeps waiting through a slow first start', async () => {
  let calls = 0;
  const ready = await waitForBackend({
    checkHealth: async () => ++calls > 90, hasExited: () => false, delay,
  });
  assert.equal(ready, true);
});

test('stops at once when the backend process has exited', async () => {
  let calls = 0;
  const ready = await waitForBackend({
    checkHealth: async () => { calls += 1; return false; }, hasExited: () => true, delay,
  });
  assert.equal(ready, false);
  assert.equal(calls, 1);
});

test('gives up after the limit', async () => {
  let calls = 0;
  const ready = await waitForBackend({
    checkHealth: async () => { calls += 1; return false; }, hasExited: () => false, delay, attempts: 5,
  });
  assert.equal(ready, false);
  assert.equal(calls, 5);
});
