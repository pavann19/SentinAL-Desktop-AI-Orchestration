import useSystemStore from '../../store/useSystemStore';
import { sendSettings } from '../../services/wsService';

/* Window controls. The bar itself moves the window. */
export default function TitleBar() {
  const { home, compact, wsStatus, setSettingsOpen, setHome } = useSystemStore();
  const desktop = window.electronAPI;
  const voice = home?.voice !== false;
  const online = wsStatus.agent === 'connected';

  return (
    <header className="title-bar">
      <span className="title-name"><i className={online ? 'is-online' : ''} />SentinAL{online ? '' : ' (connecting)'}</span>
      <button type="button" disabled={!home} aria-pressed={voice} onClick={() => { if (sendSettings({ voice: !voice })) setHome({ ...home, voice: !voice, settings: { ...home.settings, voice: !voice } }); }}>{voice ? 'Voice on' : 'Voice off'}</button>
      <button type="button" disabled={!home} onClick={() => setSettingsOpen(true)}>Settings</button>
      {desktop?.setMode && <button type="button" onClick={() => desktop.setMode(compact ? 'full' : 'compact')}>{compact ? 'Full screen' : 'Small window'}</button>}
      {desktop?.close && <button type="button" title="SentinAL keeps running. Quit from its icon near the clock." onClick={() => desktop.close()}>Hide</button>}
    </header>
  );
}
