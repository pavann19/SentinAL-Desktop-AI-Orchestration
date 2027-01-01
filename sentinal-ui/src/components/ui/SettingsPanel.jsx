import { useEffect, useState } from 'react';
import useSystemStore from '../../store/useSystemStore';
import { sendSettings } from '../../services/wsService';

/* ═══════════════════════════════════════════════════
   SETTINGS — the few things worth setting by hand.
   Saved by agentic_core/home.py on this PC.
   ═══════════════════════════════════════════════════ */

function Form({ initial }) {
  const { setSettingsOpen, home, addNotification } = useSystemStore();
  const [values, setValues] = useState(initial);
  const [startup, setStartup] = useState(null);
  const [sentWith, setSentWith] = useState(null); // what was known when Save was pressed
  const answered = sentWith !== null && home !== sentWith;
  const problems = answered ? home.problems || [] : [];

  useEffect(() => {
    window.electronAPI?.getDesktopInfo?.().then((info) => setStartup(info.startWithWindows));
  }, []);

  // The backend answers with the saved settings: close, or say what it could not save.
  useEffect(() => {
    if (answered && !(home.problems || []).length) {
      addNotification('Settings saved', 'success');
      setSettingsOpen(false);
    }
  }, [home, answered, addNotification, setSettingsOpen]);

  const set = (key) => (e) => setValues({ ...values, [key]: e.target.type === 'checkbox' ? e.target.checked : e.target.value });
  const save = (e) => {
    e.preventDefault();
    if (sendSettings(values)) setSentWith(home);
    else addNotification('Not connected yet. Try again in a moment.', 'warn');
  };

  return (
    <form className="settings-panel" role="dialog" aria-label="Settings" onSubmit={save}
      onKeyDown={(e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setSettingsOpen(false); } }}>
      <h2>Settings</h2>
      <label>Your name<input autoFocus type="text" maxLength={40} value={values.name} onChange={set('name')} /></label>
      <label>Your city, for the weather<input type="text" maxLength={80} value={values.city} onChange={set('city')} /></label>
      <label>Morning briefing at<input type="time" value={values.briefing_time} onChange={set('briefing_time')} /></label>
      <p>Leave the time empty for no briefing.</p>
      <label className="is-check"><input type="checkbox" checked={values.voice} onChange={set('voice')} />Speak answers aloud</label>
      <label className="is-check"><input type="checkbox" checked={values.suggestions} onChange={set('suggestions')} />Suggest things when something is worth it</label>
      {startup !== null && (
        <label className="is-check">
          <input type="checkbox" checked={startup} onChange={(e) => window.electronAPI.setStartWithWindows(e.target.checked).then(setStartup)} />
          Start with Windows, in the background
        </label>
      )}
      {problems.map((text) => <p key={text} role="alert">{text}</p>)}
      <footer>
        <button type="submit">Save</button>
        <button type="button" onClick={() => setSettingsOpen(false)}>Cancel</button>
      </footer>
    </form>
  );
}

export default function SettingsPanel() {
  const { settingsOpen, home } = useSystemStore();
  if (!settingsOpen || !home?.settings) return null;
  return <div className="settings-backdrop"><Form initial={home.settings} /></div>;
}
