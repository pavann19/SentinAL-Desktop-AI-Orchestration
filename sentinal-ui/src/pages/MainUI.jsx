import { useCallback, useEffect } from 'react';
import useSystemStore from '../store/useSystemStore';
import { useIdleTimer, useLiveBackend } from '../hooks/useSystem';
import { sendCommand, sendInterrupt } from '../services/wsService';

import Background from '../components/core/Background';
import CoreSystem from '../components/core/CoreSystem';
import SystemHardware from '../components/hud/SystemHardware';
import Diagnostics from '../components/hud/Diagnostics';
import Dashboard from '../components/hud/Dashboard';
import Terminal from '../components/hud/Terminal';
import TaskPanel from '../components/hud/TaskPanel';
import Notifications from '../components/ui/Notifications';
import ResultCard from '../components/ui/ResultCard';
import HomePanel from '../components/ui/HomePanel';
import SettingsPanel from '../components/ui/SettingsPanel';
import TitleBar from '../components/ui/TitleBar';
import CommandInput from '../components/ui/CommandInput';
import ConfirmationDialog from '../components/ui/ConfirmationDialog'; // FIX 6

/* ═══════════════════════════════════════════════════
   MAIN UI — Full-screen AI OS Layout
   Opens ready to use: today's items and the command box
   ═══════════════════════════════════════════════════ */

export default function MainUI() {
  const { state, mode, bootPhase, compact } = useSystemStore();

  // Activate hooks
  useIdleTimer(15000);
  useLiveBackend(); // Initializes /ws/telemetry + /ws/agent after boot

  // Ready at once: the loading screen has already covered the wait.
  useEffect(() => {
    if (!useSystemStore.getState().booted) useSystemStore.getState().finishBoot();
    const desktop = window.electronAPI;
    const setMode = (mode) => useSystemStore.setState({ compact: mode === 'compact' });
    desktop?.getDesktopInfo?.().then((info) => { setMode(info.mode); useSystemStore.setState({ hotkey: info.hotkey }); });
    desktop?.on?.('window:mode', setMode);
    return () => desktop?.removeAllListeners?.('window:mode');
  }, []);

  // ── Command handler ── Routes to live agent WebSocket
  const handleCommand = useCallback((cmd) => {
    return sendCommand(cmd);
  }, []);

  // ── Global Interrupt Listener ──
  useEffect(() => {
    const handleKey = (e) => {
      // Allow Escape to interrupt ongoing missions if system is active
      // The command line handles Escape itself while it is open.
      if (e.key === 'Escape' && !e.defaultPrevented) {
        e.preventDefault();
        if (state !== 'idle' && state !== 'cooldown') sendInterrupt();
        else useSystemStore.getState().closeResult();
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [state]);

  // ── Dynamic state classes ──
  const isIdle = state === 'idle';
  const isProcessing = state === 'processing' || state === 'speaking';
  const isSecurityMode = mode === 'security';
  const isFullyBooted = bootPhase === 'done';

  const bodyClasses = [
    isSecurityMode ? 'security-mode' : '',
    isIdle ? 'idle-mode' : '',
    isProcessing ? 'processing' : '',
    compact ? 'compact' : '',
  ].filter(Boolean).join(' ');

  return (
    <div className={`jarvis-root ${bodyClasses}`}>
      {/* ═══ BACKGROUND CANVAS ═══ */}
      <Background />

      <TitleBar />

      {/* ═══ HUD LAYER ═══ */}
      <div className={`hud-layer ${isIdle ? 'idle-hud' : ''}`}>
        {/* Crosshairs */}
        <div className="crosshair v" />
        <div className="crosshair h" />

        {/* Core System */}
        <CoreSystem />

        {/* HUD Panels — ALL appear simultaneously when bootPhase='done' */}
        <SystemHardware />
        <Diagnostics />
        <Dashboard />
        <Terminal />

        {/* Task Panel */}
        <TaskPanel />
      </div>

      {/* ═══ RESULT CARD ═══ */}
      {isFullyBooted && <HomePanel />}
      {isFullyBooted && <ResultCard />}

      {/* Command Input — outside the HUD layer, which dims while idle */}
      {isFullyBooted && <CommandInput onCommand={handleCommand} />}

      {/* ═══ NOTIFICATIONS ═══ */}
      <Notifications />

      {/* ═══ FIX 6: CONFIRMATION DIALOG — blocks UI for destructive commands ═══ */}
      <SettingsPanel />
      <ConfirmationDialog />
    </div>
  );
}
