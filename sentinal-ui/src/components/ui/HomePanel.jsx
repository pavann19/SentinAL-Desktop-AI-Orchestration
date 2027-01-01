import { useEffect, useState } from 'react';
import useSystemStore from '../../store/useSystemStore';
import { requestHome, sendCommand } from '../../services/wsService';

/* ═══════════════════════════════════════════════════
   HOME — what matters today, while nothing else is shown.
   Content comes from agentic_core/home.py.
   ═══════════════════════════════════════════════════ */

const SHORTCUTS = ['Brief me', 'My goals', 'Summarize my screen', 'What can you do'];

function greeting(hour) {
  if (hour < 5) return 'Good night';
  if (hour < 12) return 'Good morning';
  return hour < 17 ? 'Good afternoon' : 'Good evening';
}

export default function HomePanel() {
  const { home, currentTask, resultOpen, setSettingsOpen, hotkey } = useSystemStore();
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const timer = setInterval(() => {
      setNow(new Date());
      // The settings panel waits for its own answer.
      if (!useSystemStore.getState().settingsOpen) requestHome();
    }, 60_000);
    const refresh = () => { if (!document.hidden) requestHome(); };
    document.addEventListener('visibilitychange', refresh);
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', refresh); };
  }, []);

  if (currentTask || resultOpen) return null;
  const incomplete = home && (!home.settings?.name || !home.settings?.city);

  return (
    <section className="home-panel" aria-label="Today">
      <h1>{greeting(now.getHours())}{home?.name ? `, ${home.name}` : ''}</h1>
      {home?.items.length > 0 && (
        <ul>
          {home.items.map((item) => (
            <li key={item.kind}>
              <button type="button" onClick={() => sendCommand(item.say)}>
                <span className="home-kind">{item.kind}</span>
                <span className="home-text">{item.text}</span>
                <span className="home-when">{item.when}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {home && home.items.length === 0 && <p>Nothing is due today.</p>}
      <div className="home-shortcuts">
        {SHORTCUTS.map((text) => <button type="button" key={text} onClick={() => sendCommand(text)}>{text}</button>)}
        {incomplete && <button type="button" className="is-setup" onClick={() => setSettingsOpen(true)}>Add your name and city</button>}
      </div>
      {hotkey && <p className="home-hint">{hotkey} calls me up from any program</p>}
    </section>
  );
}
