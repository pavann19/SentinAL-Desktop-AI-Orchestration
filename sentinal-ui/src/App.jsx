import { lazy, Suspense, useEffect, useState } from 'react';
import CompanionCenter from './pages/CompanionCenter';
import { configureToken } from './services/wsService';
import useSystemStore from './store/useSystemStore';

const MainUI = lazy(() => import('./pages/MainUI'));
const VoiceInput = lazy(() => import('./components/ui/VoiceInput'));
const LearningPanel = lazy(() => import('./components/ui/LearningPanel'));

/** The earlier console talks to main.py, which needs its local token before connecting. */
function LegacyConsole() {
  const [token, setToken] = useState('');
  const [connected, setConnected] = useState(false);
  const rejected = useSystemStore((s) => Object.values(s.wsStatus).includes('unauthorized'));
  if (connected && !rejected) {
    return <Suspense fallback={<p>Opening legacy interface…</p>}><MainUI /><VoiceInput /><LearningPanel /></Suspense>;
  }
  return <main style={{ padding: '3rem', color: '#fff', background: '#111', minHeight: '100vh' }}>
    <h1>Connect to SentinAL</h1>
    <p>Enter the local backend token from .sentinal_token. It stays in memory for this page.</p>
    {rejected && <p role="alert">The backend rejected that token. Check it and try again.</p>}
    <form onSubmit={(event) => {
      event.preventDefault();
      configureToken(token.trim());
      setToken('');
      useSystemStore.setState({ wsStatus: { telemetry: 'connecting', agent: 'connecting' } });
      setConnected(true);
    }}>
      <label>API token <input type="password" value={token} autoComplete="off" autoFocus
        style={{ margin: '0 .75rem', padding: '.5rem', width: '24rem', maxWidth: '60vw', color: '#fff',
          background: '#1c1c1c', border: '1px solid #888', borderRadius: 4 }}
        onChange={(event) => setToken(event.target.value)} required /></label>
      <button type="submit" style={{ padding: '.5rem 1rem', color: '#fff', background: '#075b66',
        border: '1px solid #0cc', borderRadius: 4, cursor: 'pointer' }}>Connect</button>
    </form>
  </main>;
}

/** The desktop app hands over its backend's token, so its console connects by itself. */
function DesktopApp() {
  const [name, setName] = useState('');
  useEffect(() => {
    window.electronAPI.getCompanionConnection().then(({ app, token }) => {
      if (app === 'console') {
        configureToken(token);
        useSystemStore.setState({ wsStatus: { telemetry: 'connecting', agent: 'connecting' } });
      }
      setName(app);
    });
  }, []);
  if (name === 'console') return <Suspense fallback={null}><MainUI /></Suspense>;
  return name ? <CompanionCenter /> : null;
}

export default function App() {
  if (new URLSearchParams(location.search).get('legacy') === '1') return <LegacyConsole />;
  return window.electronAPI?.getCompanionConnection ? <DesktopApp /> : <CompanionCenter />;
}
