import { create } from 'zustand';

const HISTORY_KEY = 'sentinal-commands';
const PRIVATE = /pass(?:word|code|phrase)|\bpin\b|\botp\b|\bcvv\b|secret|token|api key|card number|account number/i;

function loadHistory() {
  try {
    const saved = JSON.parse(localStorage.getItem(HISTORY_KEY));
    return Array.isArray(saved) ? saved.filter((item) => typeof item === 'string').slice(-50) : [];
  } catch {
    return [];
  }
}

const useSystemStore = create((set, get) => ({
  // ── System State ──
  booted: false,
  isWaking: false,      // Confirmation phase before boot
  bootPhase: 'none',    // 'none' | 'spinup' | 'fiery' | 'flash' | 'done'
  mode: 'assist',        // 'assist' | 'security'
  state: 'offline',      // 'offline' | 'booting' | 'idle' | 'listening' | 'processing' | 'cooldown'
  
  // ── Hardware Telemetry (null = awaiting backend) ──
  cpu: null,
  ram: null,
  temp: null,
  gpu: null,
  
  // ── Extended Backend Telemetry (null = awaiting backend) ──
  envFiles: null,
  envDirs: null,
  sysUptime: null,
  sysCoreStatus: null,
  sysThreat: null,
  govClearance: null,

  // ── Telemetry Freshness Tracking ──
  lastUpdate: {}, // fieldKey -> timestamp


  // ── Task System ──
  currentTask: null,
  taskProgress: 0,
  taskStatus: 'idle',    // 'idle' | 'executing' | 'completed' | 'failed'
  taskQueue: [],
  taskSteps: [],         // what the backend reported while working
  taskStartedAt: 0,
  taskEndedAt: null,

  // ── Reasoning Model ── minutes until its free allowance returns (null = available)
  aiWait: null,
  aiWaiting: 0,          // questions kept until then

  // ── Earlier commands, oldest first; kept on this PC between sessions ──
  commandHistory: loadHistory(),

  // ── Home Screen ── today at a glance and the settings, from agentic_core/home.py
  home: null,
  settingsOpen: false,
  compact: false,      // the small window
  hotkey: null,        // the shortcut that calls SentinAL up

  // ── Logs ──
  logs: [],
  maxLogs: 50,

  // ── Notifications ──
  notifications: [],

  // ── Result Cards ── the last few answers, newest last
  results: [],
  resultIndex: 0,
  resultOpen: false,

  // ── Session Context ──
  lastTask: 'None',
  lastTaskStatus: 'Awaiting Input',

  // ── WebSocket Connection Status ──
  // 'connecting' | 'connected' | 'disconnected' | 'error'
  wsStatus: { telemetry: 'connecting', agent: 'connecting' },

  // ── FIX 6: Confirmation Dialog State ──
  // Populated when a destructive operation requires explicit user approval.
  confirmationPending: false,
  confirmationToken: null,
  confirmationSummary: null,
  confirmationCommand: null,  // The raw command text awaiting approval

  // ── Actions ──
  boot: () => set({ booted: true, state: 'booting', bootPhase: 'spinup' }),
  
  setBootPhase: (phase) => set({ bootPhase: phase }),

  setSystemState: (state) => set({ state }),

  // FIX 6: Confirmation dialog actions
  requestConfirmation: (command, token, summary) => set({ confirmationPending: true, confirmationCommand: command, confirmationToken: token, confirmationSummary: summary }),
  resolveConfirmation: () => set({ confirmationPending: false, confirmationCommand: null, confirmationToken: null, confirmationSummary: null }),
  
  toggleMode: () => set((s) => {
    const newMode = s.mode === 'assist' ? 'security' : 'assist';
    return { mode: newMode };
  }),

  setTelemetry: (data) => set((s) => {
    const now = Date.now();
    const updates = { ...s.lastUpdate };
    Object.keys(data).forEach((k) => (updates[k] = now));
    return { ...data, lastUpdate: updates };
  }),

  resetTelemetry: () => set({
    cpu: null,
    ram: null,
    temp: null,
    gpu: null,
    envFiles: null,
    envDirs: null,
    sysUptime: null,
    sysCoreStatus: null,
    sysThreat: null,
    govClearance: null,
    lastUpdate: {},
  }),

  cooldownTimerId: null,

  // ── Task Actions ──
  startTask: (name) => set((s) => {
    if (s.cooldownTimerId) clearTimeout(s.cooldownTimerId);
    return {
      currentTask: name,
      taskProgress: 0,
      taskStatus: 'executing',
      taskSteps: s.currentTask === name && s.taskStatus === 'executing' ? s.taskSteps : [],
      taskStartedAt: s.currentTask === name && s.taskStatus === 'executing' ? s.taskStartedAt : Date.now(),
      taskEndedAt: null,
      state: 'processing',
      resultOpen: false,  // an earlier answer must not cover the new task
      cooldownTimerId: null,
    };
  }),

  addTaskStep: (text) => set((s) => (
    !s.currentTask || s.taskStatus !== 'executing' || s.taskSteps.at(-1)?.text === text ? {}
      : { taskSteps: [...s.taskSteps, { id: Date.now() + Math.random(), text }].slice(-20) })),

  setAiStatus: (wait, waiting) => set((s) => (s.aiWait === wait && s.aiWaiting === waiting ? {} : { aiWait: wait, aiWaiting: waiting })),

  rememberCommand: (text) => set((s) => {
    const commandHistory = [...s.commandHistory.filter((item) => item !== text), text].slice(-50);
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify(commandHistory.filter((item) => !PRIVATE.test(item))));
    } catch { /* storage is full or off: this session still remembers */ }
    return { commandHistory };
  }),

  setHome: (home) => set({ home }),
  setSettingsOpen: (settingsOpen) => set({ settingsOpen }),

  updateTaskProgress: (progress) => set({ taskProgress: Math.min(progress, 100) }),

  completeTask: (status) => set((s) => ({
    taskStatus: status,
    taskProgress: 100,
    taskEndedAt: Date.now(),
    // state is not set here explicitly if speech is going to handle it, but we can set it to cooldown
    state: status === 'failed' ? 'cooldown' : s.state, 
    lastTask: !s.currentTask ? s.lastTask
      : s.currentTask.length > 20 ? s.currentTask.substring(0, 20) + '...' : s.currentTask,
    lastTaskStatus: status === 'completed' ? 'Completed' : 'Failed',
  })),

  setCooldownTimer: (timerId) => set((s) => {
    if (s.cooldownTimerId) clearTimeout(s.cooldownTimerId);
    return { cooldownTimerId: timerId };
  }),

  clearTask: () => set({
    currentTask: null,
    taskProgress: 0,
    taskStatus: 'idle',
    taskSteps: [],
  }),

  enqueueTask: (name) => set((s) => ({
    taskQueue: [...s.taskQueue, name],
  })),

  dequeueTask: () => set((s) => {
    const [, ...rest] = s.taskQueue;
    return { taskQueue: rest };
  }),

  // ── Log Actions ──
  addLog: (tag, text, type = 'info') => set((s) => ({
    logs: [...s.logs.slice(-s.maxLogs), { 
      id: Date.now() + Math.random(), 
      tag, 
      text, 
      type, 
      timestamp: Date.now() 
    }],
  })),

  // ── Notification Actions ──
  addNotification: (msg, type = 'info', duration = 3500) => {
    const id = Date.now() + Math.random();
    set((s) => ({
      notifications: [...s.notifications, { id, msg, type }],
    }));
    setTimeout(() => {
      set((s) => ({
        notifications: s.notifications.filter((n) => n.id !== id),
      }));
    }, duration);
  },

  showResult: (card) => set((s) => {
    const results = [...s.results, { ...card, id: Date.now() + Math.random() }].slice(-10);
    return { results, resultIndex: results.length - 1, resultOpen: true };
  }),
  closeResult: () => set({ resultOpen: false }),
  openResult: () => set((s) => ({ resultOpen: s.results.length > 0 })),
  stepResult: (by) => set((s) => ({
    resultIndex: Math.min(Math.max(s.resultIndex + by, 0), s.results.length - 1),
  })),

  finishBoot: () => set({ booted: true, state: 'idle', bootPhase: 'done' }),

  triggerWake: () => {
    const s = get();
    if (!s.booted && !s.isWaking) {
      set({ isWaking: true });
      setTimeout(() => {
        set({ isWaking: false });
        get().runBootSequence();
      }, 400);
    }
  },

  runBootSequence: () => {
    const { boot, addLog, setBootPhase, addNotification, finishBoot } = get();
    boot(); // state='booting', bootPhase='spinup'
    addLog('SYS', 'Loading OS Kernel v4.2.1...', 'warn');
    
    setTimeout(() => addLog('SYS', 'Initializing AI Modules...', 'info'), 500);
    setTimeout(() => addLog('NET', 'Connecting to Neural Grid...', 'warn'), 1000);
    
    setTimeout(() => {
      addLog('WARN', 'CRITICAL VELOCITY REACHED.', 'crit');
      setBootPhase('fiery');
    }, 1500);

    setTimeout(() => {
      addLog('OK', 'System Fully Online. Access Granted.', 'success');
      addNotification('OS SentinAL Booted Successfully', 'success');
      setBootPhase('flash');
    }, 3500);

    setTimeout(() => {
      finishBoot(); // state='idle', bootPhase='done'
    }, 3900);
  },
}));

export default useSystemStore;
