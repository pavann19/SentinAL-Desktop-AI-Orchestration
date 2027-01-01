// ═══════════════════════════════════════════════════════════════
//  SENTINAL OS — Electron Main Process
//  Wraps the existing Vite + React frontend as a native desktop app.
//  Dev mode:  loads http://localhost:5173
//  Prod mode: loads the built dist/ folder
// ═══════════════════════════════════════════════════════════════

const { app, BrowserWindow, dialog, globalShortcut, ipcMain, Menu, screen, session, Tray } = require('electron');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');
const http = require('http');
const { resolveBackendPaths, chooseApp } = require('./backend-paths.cjs');
const { waitForBackend } = require('./backend-ready.cjs');
const { compactBounds, interfaceIsStale, loadSettings, saveSettings } = require('./desktop.cjs');

// ── Configuration ────────────────────────────────────────────────
// --built: run the source checkout with the built interface, so no developer server is needed.
const USE_BUILT = !app.isPackaged && process.argv.includes('--built');
const IS_DEV = !app.isPackaged && !USE_BUILT;
const START_HIDDEN = process.argv.includes('--hidden');
const UI_ROOT = path.join(__dirname, '..');
const DEV_URL = 'http://localhost:5173';
const PROD_INDEX = path.join(__dirname, '..', 'dist', 'index.html');
const BOOT_INDEX = path.join(__dirname, 'boot.html');
const isTrustedRenderer = url => url === require('url').pathToFileURL(PROD_INDEX).href ||
  url === DEV_URL || url.startsWith(DEV_URL + '/');

let mainWindow = null;
let backendProcess = null;
let appName = 'console';
// Made for this run and handed to the backend and this app's page, so nobody types it.
const backendToken = require('crypto').randomBytes(32).toString('hex');
let booting = false;
let tray = null;
let quitting = false;
let hotkey = null;
let settings = { mode: 'full', introduced: false };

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
        const root = resolveBackendPath().devRoot;
        appName = chooseApp({ requested: process.env.SENTINAL_APP, isPackaged: app.isPackaged,
            hasConsole: fs.existsSync(path.join(root, 'main.py')) });
        const companion = appName === 'companion';
        updateStatus(companion ? 'Starting your local companion...' : 'Starting SentinAL...', 25);
        if (USE_BUILT && interfaceIsStale(UI_ROOT)) {
            updateStatus('Updating the interface...', 15);
            await buildInterface();
        }
        const venv = path.join(root, 'venv', 'Scripts', 'python.exe');
        let program;
        let args;
        if (companion) {
            program = app.isPackaged ? path.join(process.resourcesPath, 'companion-backend', 'sentinal-companion.exe')
                : process.env.SENTINAL_COMPANION_PYTHON || venv;
            args = app.isPackaged ? [] : [path.join(root, 'companion_server.py')];
        } else {
            program = process.env.SENTINAL_PYTHON || (fs.existsSync(venv) ? venv : 'python');
            args = [path.join(root, 'main.py')];
            // A local model server, for those who use one; without Ollama this does nothing.
            spawn('ollama', ['serve'], { stdio: 'ignore', windowsHide: true }).on('error', () => {});
        }
        if (path.isAbsolute(program) && !fs.existsSync(program)) {
            throw new Error('The Python runtime is missing. Rebuild the application or configure it.');
        }
        if (backendProcess && backendProcess.exitCode === null) backendProcess.kill();
        backendProcess = spawn(program, args, {
            cwd: root, windowsHide: true, shell: false,
            // Nothing reads the output here, and an unread pipe stalls the backend once full.
            stdio: 'ignore',
            env: { ...process.env, SENTINAL_API_TOKEN: backendToken, PYTHONUTF8: '1',
                ...(companion && {
                    SENTINAL_DATA_DIR: process.env.SENTINAL_DATA_DIR || path.join(app.getPath('userData'), 'companion'),
                    SENTINAL_PORT: process.env.SENTINAL_PORT || '8000' }) }
        });
        const started = backendProcess;
        let startupError = null;
        started.on('error', err => { startupError = err; });
        const ready = await waitForBackend({
            checkHealth,
            hasExited: () => started.exitCode !== null || startupError !== null,
            delay,
            onWait: (attempt, attempts) =>
                updateStatus(`Starting (${attempt}s)...`, 30 + (attempt / attempts) * 60),
        });
        if (startupError) throw startupError;
        if (!ready) throw new Error(started.exitCode !== null
            ? 'SentinAL could not start. Another service may be using its port.'
            : 'Startup timed out. You can retry safely.');
        updateStatus(companion ? 'Ready. Your microphone is off.' : 'Ready. Say “Jarvis”.', 100);
        if (IS_DEV) await window.loadURL(DEV_URL);
        else await window.loadFile(PROD_INDEX);
    } catch (error) {
        updateStatus(error.message, -1);
    } finally { booting = false; }
}

/** Rebuild dist/ after a source change; Electron itself runs Vite, so no terminal appears. */
function buildInterface() {
    return new Promise((resolve, reject) => {
        const build = spawn(process.execPath, [path.join(UI_ROOT, 'node_modules', 'vite', 'bin', 'vite.js'), 'build'],
            { cwd: UI_ROOT, windowsHide: true, stdio: 'ignore', env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' } });
        build.on('error', reject);
        build.on('exit', code => (code === 0 || fs.existsSync(PROD_INDEX) ? resolve()
            : reject(new Error('The interface could not be built. Run "npm run build" in sentinal-ui to see why.'))));
    });
}

function checkHealth() {
    return new Promise(resolve => {
        const port = process.env.SENTINAL_PORT || '8000';
        // An authenticated route, so another program on the port cannot pass for ours.
        const route = appName === 'companion' ? '/api/companion/status' : '/api/tasks';
        const req = http.get(`http://127.0.0.1:${port}${route}`,
            { headers: { Authorization: `Bearer ${backendToken}` } }, res => {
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
    minWidth: 380,
    minHeight: 480,
    frame: false,
    backgroundColor: '#020202',
    show: false,
    icon: path.join(__dirname, 'icon.ico'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      // The assistant is mostly used from behind other windows, where Chromium would slow
      // its timers to as little as one tick a minute and "Hey Jarvis" would seem ignored.
      backgroundThrottling: false,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isTrustedRenderer(url)) event.preventDefault();
  });
  // ── Load Boot Screen First ────────────────────────────────────
  mainWindow.loadFile(BOOT_INDEX);

  mainWindow.once('ready-to-show', () => {
    if (!START_HIDDEN) setMode(settings.mode, true);
    ensureServices(mainWindow);
  });

  // Closing hides it, so reminders and "Hey Jarvis" keep working. Quit is in the tray menu.
  mainWindow.on('close', event => {
    if (quitting || !tray) return;
    event.preventDefault();
    hideWindow();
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
  });
}

// ── Everyday Desktop Behaviour ──────────────────────────────────
const settingsFile = () => path.join(app.getPath('userData'), 'desktop.json');

/** 'compact' is a small window in the corner that stays on top; 'full' is the whole console. */
function setMode(mode, focus) {
  if (!mainWindow) return;
  const compact = mode === 'compact';
  settings.mode = compact ? 'compact' : 'full';
  saveSettings(settingsFile(), settings);
  if (mainWindow.isMinimized()) mainWindow.restore();
  if (mainWindow.isFullScreen()) mainWindow.setFullScreen(false);
  if (compact) {
    if (mainWindow.isMaximized()) mainWindow.unmaximize();
    const bounds = compactBounds(screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea);
    mainWindow.setBounds(bounds);
    // Moving to a monitor with another scale resizes the window, so the size is set again there.
    mainWindow.setBounds(bounds);
  }
  mainWindow.setAlwaysOnTop(compact);
  if (focus) mainWindow.show();
  else mainWindow.showInactive();
  if (!compact) mainWindow.maximize();
  mainWindow.webContents.send('window:mode', settings.mode);
  if (focus) {
    mainWindow.focus();
    mainWindow.webContents.send('window:focus-input');
  }
}

function hideWindow() {
  mainWindow?.hide();
  if (!settings.introduced) {
    settings.introduced = true;
    saveSettings(settingsFile(), settings);
    notify('SentinAL is still running', `${hotkey ? `Press ${hotkey} to call it up. ` : ''}To quit, right-click its icon here.`);
  }
}

/** The hotkey: call it up ready to type, or put it away again. */
function toggleWindow() {
  if (!mainWindow) return;
  if (mainWindow.isVisible() && mainWindow.isFocused()) hideWindow();
  else if (mainWindow.isVisible() && !mainWindow.isMinimized()) {
    mainWindow.focus();
    mainWindow.webContents.send('window:focus-input');
  } else setMode('compact', true);
}

function notify(title, text) {
  tray?.displayBalloon({ title: title.slice(0, 60), content: text.slice(0, 240) || ' ', icon: path.join(__dirname, 'icon.png') });
}

function loginItem() {
  return { path: process.execPath, args: app.isPackaged ? ['--hidden'] : [UI_ROOT, '--built', '--hidden'] };
}

function startsWithWindows() {
  return app.getLoginItemSettings(loginItem()).openAtLogin;
}

function trayMenu() {
  return Menu.buildFromTemplate([
    { label: `Open${hotkey ? `\t${hotkey}` : ''}`, click: () => setMode('compact', true) },
    { label: 'Open the full console', click: () => setMode('full', true) },
    { type: 'separator' },
    { label: 'Start with Windows', type: 'checkbox', checked: startsWithWindows(),
      click: item => app.setLoginItemSettings({ ...loginItem(), openAtLogin: item.checked }) },
    { type: 'separator' },
    { label: 'Quit SentinAL', click: quit },
  ]);
}

function quit() {
  quitting = true;
  app.quit();
}

function setUpDesktop() {
  settings = loadSettings(settingsFile());
  // The first combination no other program has taken.
  hotkey = ['Ctrl+Alt+J', 'Ctrl+Alt+Space', 'Ctrl+Shift+J'].find(keys => globalShortcut.register(keys, toggleWindow)) || null;
  tray = new Tray(path.join(__dirname, 'icon.ico'));
  tray.setToolTip(`SentinAL${hotkey ? ` (${hotkey})` : ''}`);
  tray.on('click', toggleWindow);
  tray.on('right-click', () => tray.popUpContextMenu(trayMenu()));
  tray.on('balloon-click', () => setMode('compact', true));
}

// ── App Lifecycle ───────────────────────────────────────────────
const ownsInstance = app.requestSingleInstanceLock();
if (!ownsInstance) app.quit();
app.on('second-instance', () => setMode(settings.mode, true));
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

  setUpDesktop();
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
    quitting = true;
    globalShortcut.unregisterAll();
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
ipcMain.handle('window:set-mode', (_event, mode) => setMode(mode === 'compact' ? 'compact' : 'full', true));
ipcMain.handle('window:info', () => ({ mode: settings.mode, hotkey, startWithWindows: startsWithWindows() }));
ipcMain.handle('app:start-with-windows', (_event, on) => {
  app.setLoginItemSettings({ ...loginItem(), openAtLogin: on === true });
  return startsWithWindows();
});
ipcMain.handle('window:attention', (_event, needsAnswer) => {
  if (!mainWindow) return;
  // Shown without taking the keyboard, so typing in another program is not interrupted.
  if (!mainWindow.isVisible() || mainWindow.isMinimized()) setMode('compact', false);
  else if (needsAnswer && !mainWindow.isFocused()) mainWindow.moveTop();
  if (needsAnswer && !mainWindow.isFocused()) mainWindow.flashFrame(true);
});
ipcMain.handle('app:notify', (_event, title, text) => {
  if (!mainWindow?.isVisible() || !mainWindow.isFocused()) notify(title, text);
});
ipcMain.handle('app:quit', quit);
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
    return { app: appName, token: backendToken, base: `http://127.0.0.1:${process.env.SENTINAL_PORT || '8000'}` };
});
