/* ═══════════════════════════════════════════════════════════════
   WEBSOCKET SERVICE LAYER
   
   Two isolated, self-reconnecting WebSocket connections:
   - TelemetrySocket → /ws/telemetry (recv only)
   - AgentSocket     → /ws/agent     (send + recv)
   
   Both use exponential backoff and do NOT crash the UI on failure.
   All incoming messages are routed through messageAdapter.js BEFORE
   touching the Zustand store.
   ═══════════════════════════════════════════════════════════════ */

import useSystemStore from '../store/useSystemStore';
import {
  adaptAgentMessage,
  adaptTelemetryMessage,
  adaptGovernanceLogs,
} from './messageAdapter';

const BASE_URL = 'ws://localhost:8000';
let apiToken = '';
export function configureToken(token) { apiToken = token; }
const MAX_BACKOFF_MS = 30_000;

// ── Connection status reporting ──────────────────────────────────
// Updates a lightweight connection status in the store.
// We add `wsStatus` field — no layout/animation impact.
function setWsStatus(channel, status) {
  useSystemStore.setState((s) => ({
    wsStatus: { ...s.wsStatus, [channel]: status },
  }));
}


/* ════════════════════════════════════════════════════════════════
   TELEMETRY SOCKET — /ws/telemetry
   Receive-only. 1s cadence from server.
   ════════════════════════════════════════════════════════════════ */
class TelemetrySocket {
  constructor() {
    this._ws = null;
    this._backoff = 1_000;
    this._destroyed = false;
    this._retryTimer = null;
  }

  connect() {
    if (this._destroyed) return;
    setWsStatus('telemetry', 'connecting');

    const ws = new WebSocket(`${BASE_URL}/ws/telemetry`);
    this._ws = ws;

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: 'authenticate', token: apiToken }));
      this._backoff = 1_000; // reset backoff on success
      setWsStatus('telemetry', 'authenticating');
      console.debug('[WS:telemetry] Connected.');
    };

    ws.onmessage = (ev) => {
      try {
        const payload = JSON.parse(ev.data);
        if (payload.type === 'authenticated') {
          setWsStatus('telemetry', 'connected');
          return;
        }
        
        if (payload.type === 'wake' || payload.type === 'wake_ack') {
          useSystemStore.getState().triggerWake();
          window.electronAPI?.attention?.(false);  // called by voice: show the window if it is hidden
          return;
        }

        const store = useSystemStore.getState();

        if (payload.type === 'reminder_due') {
          const text = payload.message || `Reminder: ${payload.description}`;
          store.addLog('REMINDER', text, 'success');
          window.electronAPI?.notify?.('SentinAL', text);
          requestHome();
          if (payload.card) store.showResult(payload.card);
          else store.addNotification(text, 'success', 15000);
          return;
        }

        if (payload.ai) store.setAiStatus(payload.ai.wait_minutes ?? null, payload.ai.waiting ?? 0);

        // ── 1. Throttled Telemetry Update ──
        const hw = adaptTelemetryMessage(payload);
        if (hw) {
          store.setTelemetry(hw);
        }

        // ── 2. Governance Logs (passive, non-destructive) ──
        // Only add novel log entries if system is in idle state to
        // avoid polluting the terminal during active agent tasks.
        if (store.state === 'idle' || store.state === 'cooldown') {
          const govLogs = adaptGovernanceLogs(payload);
          // Only add the latest entry (avoid log flooding on reconnect)
          if (govLogs.length > 0) {
            const latest = govLogs[govLogs.length - 1];
            if (latest.text.trim() && latest.text !== '[INFO] ') {
              store.addLog(latest.tag, latest.text, latest.type);
            }
          }
        }
      } catch {
        // Silently discard malformed frames
      }
    };

    ws.onerror = () => {
      setWsStatus('telemetry', 'error');
      // [INDUSTRY STANDARD] UI HYDRATION: Preserve last known state instead of resetting telemetry
    };

    ws.onclose = (event) => {
      this._authenticated = false;
      if (event.code === 1008) {
        this._destroyed = true;
        setWsStatus('telemetry', 'unauthorized');
        return;
      }
      if (this._destroyed) return;
      setWsStatus('telemetry', 'disconnected');
      // [INDUSTRY STANDARD] UI HYDRATION: Do not clear visual dashboard on micro-disconnects
      console.warn(`[WS:telemetry] Disconnected. Retrying in ${this._backoff / 1000}s...`);
      this._retryTimer = setTimeout(() => {
        this._backoff = Math.min(this._backoff * 2, MAX_BACKOFF_MS);
        this.connect();
      }, this._backoff);
    };
  }

  destroy() {
    this._destroyed = true;
    clearTimeout(this._retryTimer);
    this._ws?.close();
  }
}


/* ════════════════════════════════════════════════════════════════
   AGENT SOCKET — /ws/agent
   Full-duplex. Send commands, receive execution stream.
   ════════════════════════════════════════════════════════════════ */
class AgentSocket {
  constructor() {
    this._ws = null;
    this._backoff = 1_000;
    this._destroyed = false;
    this._retryTimer = null;
    this._currentTaskName = null;
    this._authenticated = false;
  }

  connect() {
    if (this._destroyed) return;
    this._authenticated = false;
    setWsStatus('agent', 'connecting');

    const ws = new WebSocket(`${BASE_URL}/ws/agent`);
    this._ws = ws;

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: 'authenticate', token: apiToken }));
      this._backoff = 1_000;
      setWsStatus('agent', 'authenticating');
      console.debug('[WS:agent] Connected.');


    };

    ws.onmessage = (ev) => {
      try {
        const payload = JSON.parse(ev.data);
        if (payload.type === 'authenticated') {
          this._authenticated = true;
          useSystemStore.getState().addLog('SYS', 'Authenticated agent connection established.', 'success');
          setWsStatus('agent', 'connected');
          requestHome();
          return;
        }
        if (payload.type === 'confirmation_required') {
          const store = useSystemStore.getState();
          // Nothing runs until the user answers, so the interface is not busy.
          store.setSystemState('idle');
          store.clearTask();
          store.requestConfirmation(payload.prompt, payload.confirm_token, payload.message);
          window.electronAPI?.attention?.(true);
          return;
        }
        if (payload.type === 'home') {
          useSystemStore.getState().setHome(payload);
          return;
        }
        const adapted = adaptAgentMessage(payload);
        if (payload.type === 'voice_transcript') {
          window.dispatchEvent(new CustomEvent('sentinal-voice-transcript', { detail: payload }));
          return;
        }
        const store = useSystemStore.getState();

        // ── 1. System State Transition ──
        if (adapted.systemState) {
          store.setSystemState(adapted.systemState);
        }

        // ── 2. Task Lifecycle ──
        if (adapted.taskAction === 'start' && this._currentTaskName) {
          store.startTask(this._currentTaskName);
        }
        if (payload.type === 'execution_step' && payload.stage === 'reasoning') store.addTaskStep(payload.message);
        if (adapted.taskAction === 'complete') {
          store.completeTask('completed');
          if (payload.card) store.showResult(payload.card);
          requestHome();  // a reminder or goal may have changed
        }
        if (adapted.taskAction === 'speech_start') {
          // System state already set to speaking by adapted.systemState
          if (store.cooldownTimerId) clearTimeout(store.cooldownTimerId);
        }
        if (adapted.taskAction === 'speech_end') {
          // Lock in the cooldown state and set managed timer
          const timerId = setTimeout(() => {
            const s = useSystemStore.getState();
            if (s.state === 'cooldown') {
              s.setSystemState('idle');
              s.clearTask();
            }
          }, 2500);
          store.setCooldownTimer(timerId);
        }
        if (adapted.taskAction === 'fail') {
          store.completeTask('failed');
          const timerId = setTimeout(() => {
            const s = useSystemStore.getState();
            if (s.state === 'cooldown') {
              s.setSystemState('idle');
              s.clearTask();
            }
          }, 2500);
          store.setCooldownTimer(timerId);
        }

        // ── 3. Log Entry ──
        store.addLog(adapted.log.tag, adapted.log.text, adapted.log.type);

        // ── 4. Notification (if any) ──
        if (adapted.notification) {
          store.addNotification(adapted.notification.msg, adapted.notification.type);
        }
      } catch {
        // Silently discard malformed frames
      }
    };

    ws.onerror = () => {
      setWsStatus('agent', 'error');
    };

    ws.onclose = (event) => {
      this._authenticated = false;
      if (event.code === 1008) {
        this._destroyed = true;
        setWsStatus('agent', 'unauthorized');
        return;
      }
      if (this._destroyed) return;
      setWsStatus('agent', 'disconnected');
      useSystemStore.getState().resolveConfirmation();
      console.warn(`[WS:agent] Disconnected. Retrying in ${this._backoff / 1000}s...`);
      useSystemStore.getState().addLog('WARN', 'Agent link lost. Reconnecting...', 'warn');

      this._retryTimer = setTimeout(() => {
        this._backoff = Math.min(this._backoff * 2, MAX_BACKOFF_MS);
        this.connect();
      }, this._backoff);
    };
  }

  /**
   * sendCommand(text)
   * Sends a command to the agent. Only dispatches if connection is open.
   * Returns true if sent, false if buffered/failed.
   */
  sendCommand(text, confirmToken = null) {
    if (!text?.trim()) return false;

    this._currentTaskName = text;

    if (!this._authenticated || !this._ws || this._ws.readyState !== WebSocket.OPEN) {
      useSystemStore.getState().addLog('ERR', 'Agent link not ready. Command was not sent.', 'warn');
      return false;
    }

    this._ws.send(JSON.stringify({ type: 'command', text, confirm_token: confirmToken }));
    return true;
  }

  /**
   * sendInterrupt()
   * Signals the backend to halt the current mission.
   */
  sendConfirmation(token, approved) {
    if (!this._ws || this._ws.readyState !== WebSocket.OPEN) return false;
    this._ws.send(JSON.stringify({ type: approved ? 'confirm' : 'deny_confirmation', confirm_token: token }));
    return true;
  }

  sendInterrupt() {
    if (!this._authenticated) return;
    this._ws?.send(JSON.stringify({ type: 'interrupt' }));
    useSystemStore.getState().addLog('SYS', 'Interrupt signal sent. Halting mission.', 'warn');
  }

  destroy() {
    this._destroyed = true;
    clearTimeout(this._retryTimer);
    this._ws?.close();
  }
}


/* ════════════════════════════════════════════════════════════════
   SINGLETON INSTANCES
   One socket per connection — initialized once, reused app-wide.
   ════════════════════════════════════════════════════════════════ */
let _telemetrySocket = null;
let _agentSocket = null;

export function initializeSockets() {
  if (!_telemetrySocket) {
    _telemetrySocket = new TelemetrySocket();
    _telemetrySocket.connect();
  }
  if (!_agentSocket) {
    _agentSocket = new AgentSocket();
    _agentSocket.connect();
  }
}

export function destroySockets() {
  _telemetrySocket?.destroy();
  _agentSocket?.destroy();
  _telemetrySocket = null;
  _agentSocket = null;
}

export function sendCommand(text, confirmToken = null) {
  return _agentSocket?.sendCommand(text, confirmToken) ?? false;
}

function sendPlain(message) {
  const socket = _agentSocket?._ws;
  if (!_agentSocket?._authenticated || socket?.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify(message));
  return true;
}

/** Ask for today at a glance; the answer arrives as a 'home' message. */
export function requestHome() {
  return sendPlain({ type: 'home' });
}

export function sendSettings(values) {
  return sendPlain({ type: 'settings', values });
}

export function sendInterrupt() {
  _agentSocket?.sendInterrupt();
}

export function sendConfirmation(token, approved) {
  return _agentSocket?.sendConfirmation(token, approved) ?? false;
}

export function sendVoiceClip(audio, sampleRate, provider, requestId) {
  const socket = _agentSocket?._ws;
  if (!socket || socket.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify({ type: 'voice_transcribe', audio, sample_rate: sampleRate,
    provider, consent: provider === 'google', request_id: requestId }));
  return true;
}

export function beginManualVoiceCapture() {
  const socket = _agentSocket?._ws;
  if (!socket || socket.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify({ type: 'voice_capture_start' }));
  return true;
}
