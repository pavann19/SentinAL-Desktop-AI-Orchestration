const path = require('node:path');

function resolveBackendPaths({ isPackaged, resourcesPath, sourceRoot }) {
  const root = isPackaged ? resourcesPath : path.resolve(sourceRoot);
  if (!root) throw new Error('Backend root is required');
  return { devRoot: root, prodRoot: root };
}

// The desktop app listens on launch: the console's backend (main.py) waits for the wake
// word. The companion never listens on its own, so it opens only when asked for, or
// when the installer carries no main.py.
function chooseApp({ requested, isPackaged, hasConsole }) {
  if (requested === 'companion') return 'companion';
  return isPackaged && !hasConsole ? 'companion' : 'console';
}

module.exports = { resolveBackendPaths, chooseApp };
