// ═══════════════════════════════════════════════════════════════
//  SENTINAL OS — Electron Main Process
//  Wraps the existing Vite + React frontend as a native desktop app.
//  Dev mode:  loads http://localhost:5173
//  Prod mode: loads the built dist/ folder
// ═══════════════════════════════════════════════════════════════

const { app, BrowserWindow, dialog, ipcMain, session } = require('electron');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');
const http = require('http');
const { resolveBackendPaths } = require('./backend-paths.cjs');
const { waitForBackend } = require('./backend-ready.cjs');

// ── Configuration ────────────────────────────────────────────────
const IS_DEV = !app.isPackaged;
const DEV_URL = 'http://localhost:5173';
const PROD_INDEX = path.join(__dirname, '..', 'dist', 'index.html');
const BOOT_INDEX = path.join(__dirname, 'boot.html');
const isTrustedRenderer = url => url === require('url').pathToFileURL(PROD_INDEX).href ||
  url === DEV_URL || url.startsWith(DEV_URL + '/');

let mainWindow = null;
let backendProcess = null;
const companionToken = require('crypto').randomBytes(32).toString('hex');
let booting = false;

/**
 * Robust path resolution for background services. 
 * Handles differences between Dev (source) and Prod (installed asar).
 */
function resolveBackendPath() {
    return resolveBackendPaths({
        isPackaged: app.isPackaged,
        resourcesPath: process.resourcesPath,
        sourceRoot: path.join(__dirname, '..', '..'),
    });
}

async function ensureServices(window) {
    if (booting) return;
    booting = true;
    const updateStatus = (message, progress) => {
        window.webContents.send('status-update', { message, progress });
        window.webContents.executeJavaScript(`window.postMessage(${JSON.stringify({type:'status',message,progress})}, '*')`).catch(() => {});
    };
    try {
        updateStatus('Starting your local companion...', 25);
        const root = resolveBackendPath().devRoot;
        const executable = path.join(process.resourcesPath, 'companion-backend', 'sentinal-companion.exe');
        const python = process.env.SENTINAL_COMPANION_PYTHON || path.join(root, 'venv', 'Scripts', 'python.exe');
        const program = app.isPackaged ? executable : python;
        const args = app.isPackaged ? [] : [path.join(root, 'companion_server.py')];
        if (!fs.existsSync(program)) throw new Error('Companion runtime is missing. Rebuild the application or configure the development Python runtime.');
        if (backendProcess && backendProcess.exitCode === null) backendProcess.kill();
        backendProcess = spawn(program, args, {
            cwd: root, windowsHide: true, shell: false,
            // Nothing reads the output here, and an unread pipe stalls the backend once full.
            stdio: 'ignore',
            env: { ...process.env, SENTINAL_API_TOKEN: companionToken,
                SENTINAL_DATA_DIR: process.env.SENTINAL_DATA_DIR || path.join(app.getPath('userData'), 'companion'),
                SENTINAL_PORT: process.env.SENTINAL_PORT || '8000', PYTHONUTF8: '1' }
        });
        const started = backendProcess;
        let startupError = null;
        started.on('error', err => { startupError = err; });
        const ready = await waitForBackend({
            checkHealth,
            hasExited: () => started.exitCode !== null || startupError !== null,
            delay,
            onWait: (attempt, attempts) =>
                updateStatus(`Connecting to your companion (${attempt}s)...`, 30 + (attempt / attempts) * 60),
        });
        if (startupError) throw startupError;
        if (!ready) throw new Error(started.exitCode !== null
            ? 'Companion could not start. Another service may be using its port.'
            : 'Companion startup timed out. You can retry safely.');
        updateStatus('Ready. Your microphone is off.', 100);
        if (IS_DEV) await window.loadURL(DEV_URL);
        else await window.loadFile(PROD_INDEX);
    } catch (error) {
        updateStatus(error.message, -1);
    } finally { booting = false; }
}

function checkHealth() {
    return new Promise(resolve => {
        const port = process.env.SENTINAL_PORT || '8000';
        const req = http.get(`http://127.0.0.1:${port}/api/companion/status`,
            { headers: { Authorization: `Bearer ${companionToken}` } }, res => {
                res.resume(); resolve(res.statusCode === 200);
            });
        req.on('error', () => resolve(false));
        req.setTimeout(800, () => { req.destroy(); resolve(false); });
    });
}

function delay(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1920,
    height: 1080,
    minWidth: 720,
    minHeight: 720,
    frame: false,
    fullscreen: true,
    backgroundColor: '#020202',
    show: false,
    icon: path.join(__dirname, '..', 'public', 'favicon.svg'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isTrustedRenderer(url)) event.preventDefault();
  });
  // ── Load Boot Screen First ────────────────────────────────────
  mainWindow.loadFile(BOOT_INDEX);

  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
    mainWindow.focus();
    ensureServices(mainWindow);
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  // ── Keyboard Shortcuts ────────────────────────────────────────
  mainWindow.webContents.on('before-input-event', (event, input) => {
    if (input.key === 'F11' && input.type === 'keyDown') {
      mainWindow.setFullScreen(!mainWindow.isFullScreen());
      event.preventDefault();
    }
    if (input.key === 'Escape' && input.type === 'keyDown' && mainWindow.isFullScreen()) {
      mainWindow.setFullScreen(false);
      event.preventDefault();
    }
  });
}

// ── App Lifecycle ───────────────────────────────────────────────
const ownsInstance = app.requestSingleInstanceLock();
if (!ownsInstance) app.quit();
app.on('second-instance', () => { mainWindow?.show(); mainWindow?.focus(); });
app.whenReady().then(() => {
  if (!ownsInstance) return;
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback) => {
    const allowed = ['media', 'microphone', 'audioCapture'];
    if (allowed.includes(permission)) {
      callback(true);
    } else {
      callback(false);
    }
  });

  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});

// ── Cleanup Process on Exit ─────────────────────────────────────
app.on('before-quit', () => {
    if (backendProcess) {
        console.debug("Terminating Backend Process...");
        backendProcess.kill();
    }
    // We optionally keep Ollama alive as it's often a shared service
});

// ── IPC Handlers ────────────────────────────────────────────────
ipcMain.handle('window:minimize', () => mainWindow?.minimize());
ipcMain.handle('window:maximize', () => {
  if (mainWindow?.isMaximized()) {
    mainWindow.unmaximize();
  } else {
    mainWindow?.maximize();
  }
});
ipcMain.handle('window:close', () => mainWindow?.close());
ipcMain.handle('window:toggleFullscreen', () => {
  mainWindow?.setFullScreen(!mainWindow?.isFullScreen());
});
ipcMain.handle('window:isFullscreen', () => mainWindow?.isFullScreen());

ipcMain.handle('system:platform', () => process.platform);
ipcMain.handle('system:version', () => app.getVersion());
ipcMain.handle('system:boot-retry', () => {
    if (mainWindow) {
        ensureServices(mainWindow);
    }
});

ipcMain.handle('dialog:choose-folder', async event => {
    const url = event.senderFrame?.url || '';
    if (event.sender !== mainWindow?.webContents || !isTrustedRenderer(url)) throw new Error('Untrusted renderer');
    const picked = await dialog.showOpenDialog(mainWindow, { properties: ['openDirectory'] });
    return picked.canceled ? null : picked.filePaths[0];
});

// Credentials remain in renderer memory and are available only to this app's page.
ipcMain.handle('companion:connection', event => {
    const url = event.senderFrame?.url || '';
    if (event.sender !== mainWindow?.webContents || !isTrustedRenderer(url)) throw new Error('Untrusted renderer');
    return { token: companionToken, base: `http://127.0.0.1:${process.env.SENTINAL_PORT || '8000'}` };
});
