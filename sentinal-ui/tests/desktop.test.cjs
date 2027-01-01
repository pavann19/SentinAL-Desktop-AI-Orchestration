const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { compactBounds, interfaceIsStale, loadSettings, saveSettings } = require('../electron/desktop.cjs');

const temporary = () => fs.mkdtempSync(path.join(os.tmpdir(), 'sentinal-desktop-'));

test('the small window sits in the corner and always fits the screen', () => {
  assert.deepEqual(compactBounds({ x: 0, y: 0, width: 1536, height: 816 }), { x: 1060, y: 124, width: 460, height: 680 });
  for (const area of [{ x: -1920, y: 0, width: 1920, height: 1040 }, { x: 0, y: 40, width: 400, height: 500 }]) {
    const b = compactBounds(area);
    assert.ok(b.x >= area.x && b.y >= area.y && b.x + b.width <= area.x + area.width && b.y + b.height <= area.y + area.height);
  }
});

test('settings survive a restart, and a damaged file is replaced by defaults', () => {
  const file = path.join(temporary(), 'sub', 'desktop.json');
  assert.deepEqual(loadSettings(file), { mode: 'full', introduced: false });
  saveSettings(file, { mode: 'compact', introduced: true });
  assert.deepEqual(loadSettings(file), { mode: 'compact', introduced: true });
  fs.writeFileSync(file, '{oops');
  assert.equal(loadSettings(file).mode, 'full');
});

test('the interface is rebuilt only after its source changed', () => {
  const root = temporary();
  fs.mkdirSync(path.join(root, 'src', 'deep'), { recursive: true });
  fs.writeFileSync(path.join(root, 'src', 'deep', 'a.jsx'), '');
  assert.equal(interfaceIsStale(root), true);
  fs.mkdirSync(path.join(root, 'dist'));
  fs.writeFileSync(path.join(root, 'dist', 'index.html'), '');
  const later = new Date(Date.now() + 5000);
  fs.utimesSync(path.join(root, 'dist', 'index.html'), later, later);
  assert.equal(interfaceIsStale(root), false);
  const latest = new Date(Date.now() + 10000);
  fs.utimesSync(path.join(root, 'src', 'deep', 'a.jsx'), latest, latest);
  assert.equal(interfaceIsStale(root), true);
});
