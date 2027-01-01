// Parts of the everyday desktop behaviour that do not need Electron, so they can be tested.
const fs = require('fs');
const path = require('path');

const DEFAULTS = { mode: 'full', introduced: false };

function loadSettings(file) {
  try {
    const saved = JSON.parse(fs.readFileSync(file, 'utf8'));
    return { mode: saved.mode === 'compact' ? 'compact' : 'full', introduced: saved.introduced === true };
  } catch {
    return { ...DEFAULTS };
  }
}

function saveSettings(file, settings) {
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify(settings));
  } catch (error) {
    console.warn(`Window settings not saved: ${error.code}`);
  }
}

/** A small window in the bottom right corner, never larger than the screen. */
function compactBounds({ x, y, width, height }) {
  const w = Math.min(460, width);
  const h = Math.min(680, height - 24);
  return { x: x + width - w - Math.min(16, width - w), y: y + height - h - 12, width: w, height: h };
}

function newest(target) {
  const info = fs.statSync(target, { throwIfNoEntry: false });
  if (!info) return 0;
  if (!info.isDirectory()) return info.mtimeMs;
  return Math.max(0, ...fs.readdirSync(target).map(name => newest(path.join(target, name))));
}

/** Whether the interface's source changed after dist/ was last built. */
function interfaceIsStale(root) {
  const built = fs.statSync(path.join(root, 'dist', 'index.html'), { throwIfNoEntry: false });
  return !built || ['src', 'public', 'index.html', 'vite.config.js'].some(name => newest(path.join(root, name)) > built.mtimeMs);
}

module.exports = { compactBounds, interfaceIsStale, loadSettings, saveSettings };
