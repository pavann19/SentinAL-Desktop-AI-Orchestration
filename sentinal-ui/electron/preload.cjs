// ═══════════════════════════════════════════════════════════════
//  SENTINAL OS — Electron Preload Script
//  Secure bridge between the renderer (React) and main process.
//  Exposes only safe, whitelisted APIs via contextBridge.
// ═══════════════════════════════════════════════════════════════

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  getCompanionConnection: () => ipcRenderer.invoke('companion:connection'),
  chooseFolder: () => ipcRenderer.invoke('dialog:choose-folder'),
  // ── Window Controls ───────────────────────────────────────────
  minimize: () => ipcRenderer.invoke('window:minimize'),
  maximize: () => ipcRenderer.invoke('window:maximize'),
  close: () => ipcRenderer.invoke('window:close'),
  // Small window in the corner, or the full console
  setMode: (mode) => ipcRenderer.invoke('window:set-mode', mode),
  setStartWithWindows: (on) => ipcRenderer.invoke('app:start-with-windows', on === true),
  getDesktopInfo: () => ipcRenderer.invoke('window:info'),
  // Bring the window up when it is hidden and something needs to be seen
  attention: (needsAnswer) => ipcRenderer.invoke('window:attention', needsAnswer === true),
  notify: (title, text) => ipcRenderer.invoke('app:notify', String(title), String(text)),
  quit: () => ipcRenderer.invoke('app:quit'),
  toggleFullscreen: () => ipcRenderer.invoke('window:toggleFullscreen'),
  isFullscreen: () => ipcRenderer.invoke('window:isFullscreen'),

  // ── System Info ───────────────────────────────────────────────
  getPlatform: () => ipcRenderer.invoke('system:platform'),
  getVersion: () => ipcRenderer.invoke('system:version'),

  // ── IPC Event Bridge ──────────────────────────────────────────
  // Allows the React app to listen for events from the main process
  on: (channel, callback) => {
    const validChannels = ['system:update', 'window:state-change', 'window:focus-input', 'window:mode'];
    if (validChannels.includes(channel)) {
      ipcRenderer.on(channel, (event, ...args) => callback(...args));
    }
  },
  removeAllListeners: (channel) => {
    ipcRenderer.removeAllListeners(channel);
  },

  // ── Runtime Detection ─────────────────────────────────────────
  isElectron: true,
  retryBoot: () => ipcRenderer.invoke('system:boot-retry'),
});
