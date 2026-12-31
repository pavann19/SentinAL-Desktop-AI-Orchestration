import { useCallback, useEffect, useRef, useState } from 'react';
import './CompanionCenter.css';

const BASE = location.protocol === 'file:' || location.port === '5173' ? 'http://127.0.0.1:8000' : location.origin;
const empty = { id: '', name: '', root: '', documents: [], checks: [], targets: [], proactive: false,
  ai: { mode: 'hybrid', local_model: '', cloud_model: '', share_content: false, prefer_cloud: false,
    daily_budget_usd: 0, input_usd_per_million: 0, output_usd_per_million: 0 } };
const activeStates = new Set(['queued', 'running', 'needs_approval']);
const lines = value => value.split('\n').map(s => s.trim()).filter(Boolean);

export default function CompanionCenter() {
  const [token, setToken] = useState('');
  const [base, setBase] = useState(BASE);
  const [connected, setConnected] = useState(false);
  const [workspaces, setWorkspaces] = useState([]);
  const [workspace, setWorkspace] = useState(localStorage.getItem('sentinal-workspace') || '');
  const [jobs, setJobs] = useState([]);
  const [memory, setMemory] = useState([]);
  const [inbox, setInbox] = useState([]);
  const [view, setView] = useState('missions');
  const [draft, setDraft] = useState(empty);
  const [editing, setEditing] = useState(false);
  const [scripts, setScripts] = useState('');
  const [outputs, setOutputs] = useState('');
  const [python, setPython] = useState('');
  const [apps, setApps] = useState('');
  const [files, setFiles] = useState('');
  const [urls, setUrls] = useState('');
  const [prompt, setPrompt] = useState('');
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [voiceReply, setVoiceReply] = useState(false);
  const [note, setNote] = useState('');
  const [noteId, setNoteId] = useState(null);
  const [diagnostics, setDiagnostics] = useState(null);
  const [pilot, setPilot] = useState({ status: 'not_started' });
  const session = useRef(localStorage.getItem('sentinal-session') || crypto.randomUUID());
  const capture = useRef(null);
  const lastSpoken = useRef(null);
  const polling = useRef(false);
  const commandRef = useRef(null);
  useEffect(() => { localStorage.setItem('sentinal-session', session.current); }, []);

  const request = useCallback(async (path, method = 'GET', body) => {
    const response = await fetch(`${base}/api/companion${path}`, { method,
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'X-Companion-Session': session.current },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}) });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Please check the supplied settings.');
    return result;
  }, [token, base]);

  const refresh = useCallback(async () => {
    if (!connected || !workspace || polling.current) return;
    polling.current = true;
    try {
      const [tasks, memories, notices, report] = await Promise.all([
        request(`/workspaces/${workspace}/jobs`), request(`/workspaces/${workspace}/memory`), request(`/workspaces/${workspace}/inbox`),
        request(`/workspaces/${workspace}/pilot`),
      ]);
      setJobs(tasks); setMemory(memories); setInbox(notices); setPilot(report);
    } catch (e) { setError(e.message); }
    finally { polling.current = false; }
  }, [connected, workspace, request]);

  useEffect(() => {
    if (!connected) return;
    refresh();
    const timer = setInterval(refresh, 1200);
    return () => clearInterval(timer);
  }, [connected, refresh]);

  const connect = useCallback(async () => {
    try {
      const state = await request('/status');
      const list = await request('/workspaces');
      setDiagnostics(state); setWorkspaces(list); setConnected(true); setError('');
      if (!list.some(w => w.id === workspace)) setWorkspace(list[0]?.id || '');
      if (!list.length) setView('setup');
    } catch (e) { setConnected(false); setError(e.message); }
  }, [request, workspace]);

  useEffect(() => {
    let alive = true;
    window.electronAPI?.getCompanionConnection?.().then(data => {
      if (alive && data?.token) { setBase(data.base || BASE); setToken(data.token); }
    }).catch(() => {});
    return () => { alive = false; capture.current?.(true); speechSynthesis.cancel(); };
  }, []);

  useEffect(() => {
    if (window.electronAPI && token && !connected) connect();
  }, [token, connected, connect]);

  const currentConfig = workspaces.find(w => w.id === workspace);
  const active = jobs.find(j => activeStates.has(j.state));
  const state = listening ? 'listening' : speaking ? 'speaking' : active?.state === 'running' ? 'executing'
    : active?.state === 'needs_approval' ? 'awaiting approval' : sending || active?.state === 'queued' ? 'thinking' : connected ? 'ready' : 'disconnected';

  const stop = useCallback(async () => {
    capture.current?.(true); speechSynthesis.cancel(); setSpeaking(false);
    try {
      await Promise.all(jobs.filter(j => activeStates.has(j.state)).map(j =>
        request(`/workspaces/${workspace}/jobs/${j.id}/cancel`, 'POST')));
      await refresh();
    } catch (e) { setError(e.message); }
  }, [jobs, workspace, request, refresh]);

  useEffect(() => {
    const key = e => {
      if (e.key === 'Escape') stop();
      if (e.ctrlKey && e.code === 'Space') { e.preventDefault(); commandRef.current?.focus(); }
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [stop]);

  useEffect(() => {
    const latest = jobs.find(j => j.state === 'completed' && j.result.summary);
    if (!voiceReply || !latest || lastSpoken.current === latest.id) return;
    lastSpoken.current = latest.id;
    const voice = speechSynthesis.getVoices().find(v => v.localService && v.lang.startsWith('en'));
    if (!voice) { setError('No local English speech voice is available. Text remains available.'); return; }
    const utterance = new SpeechSynthesisUtterance(latest.result.summary.slice(0, 700));
    utterance.voice = voice;
    utterance.onstart = () => setSpeaking(true);
    utterance.onend = utterance.onerror = () => setSpeaking(false);
    speechSynthesis.speak(utterance);
  }, [jobs, voiceReply]);

  async function send(value = prompt) {
    if (/^(stop|cancel)[.!]?$/i.test(value.trim())) { await stop(); setPrompt(''); return; }
    setSending(true); setError('');
    try {
      await request(`/workspaces/${workspace}/commands`, 'POST', { prompt: value, idempotency_key: crypto.randomUUID() });
      setPrompt(''); setView('missions'); await refresh();
    } catch (e) { setError(e.message); }
    finally { setSending(false); }
  }

  function edit(config = empty) {
    setDraft(structuredClone(config));
    setEditing(Boolean(config.id));
    setPython(config.checks[0]?.argv[0] || '');
    setScripts(config.checks.map(c => c.argv.slice(1).join(' ')).join('\n'));
    setOutputs(config.checks.map(c => c.postconditions?.[0]?.path || '').join('\n'));
    setApps(config.targets.filter(t => t.kind === 'app').map(t => t.path).join('\n'));
    setFiles(config.targets.filter(t => t.kind === 'file').map(t => t.path).join('\n'));
    setUrls(config.targets.filter(t => t.kind === 'url').map(t => t.url).join('\n'));
    setView('setup');
  }

  async function saveWorkspace(e) {
    e.preventDefault(); setError('');
    try {
      // Only the folder is needed; the name, ID and documents follow from it.
      const root = draft.root.trim();
      const name = draft.name.trim() || root.replace(/[\\/]+$/, '').split(/[\\/]/).pop().replace(/:$/, '') || 'Workspace';
      let id = draft.id.trim();
      if (!id) {
        const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'workspace';
        id = slug;
        for (let n = 2; workspaces.some(w => w.id === id); n += 1) id = `${slug}-${n}`;  // Never overwrite one.
      }
      const config = { ...draft, id, name, root, select_documents: !editing, targets: [...lines(apps).map(path => ({ kind: 'app', path })),
        ...lines(files).map(path => ({ kind: 'file', path })), ...lines(urls).map(url => ({ kind: 'url', url }))],
        checks: lines(scripts).map((script, i) => {
          const expected = outputs.split('\n')[i]?.trim();
          const previous = draft.checks[i]?.postconditions || [];
          return { name: draft.checks[i]?.name || `Check ${i + 1}`, argv: [python, ...script.match(/(?:[^\s"]+|"[^"]*")+/g).map(s => s.replace(/^"|"$/g, ''))],
            timeout: draft.checks[i]?.timeout || 30,
            postconditions: expected ? (previous.some(c => c.path === expected) ? previous : [{ kind: 'file_exists', path: expected }]) : [] };
        }) };
      const saved = await request(`/workspaces/${config.id}`, 'PUT', config);
      setWorkspaces(await request('/workspaces')); setWorkspace(saved.id);
      localStorage.setItem('sentinal-workspace', saved.id); setView('missions');
    } catch (e2) { setError(e2.message); }
  }

  async function chooseFolder() {
    const picked = await window.electronAPI.chooseFolder();
    if (picked) setDraft(current => ({ ...current, root: picked }));
  }

  async function microphone() {
    if (listening) { capture.current?.(); return; }
    speechSynthesis.cancel(); setError('');
    let stream, context;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true } });
      context = new AudioContext();
      await context.resume();
      const source = context.createMediaStreamSource(stream);
      await context.audioWorklet.addModule(new URL('./pcm-capture-worklet.js', document.baseURI).href);
      const recorder = new AudioWorkletNode(context, 'pcm-capture');
      const gain = context.createGain(); gain.gain.value = 0;
      const chunks = [];
      recorder.port.onmessage = e => chunks.push(e.data);
      source.connect(recorder); recorder.connect(gain); gain.connect(context.destination);
      setListening(true);
      const timer = setTimeout(() => capture.current?.(), 8000);
      let done = false;
      capture.current = async (discard = false) => {
        if (done) return; done = true; clearTimeout(timer);
        recorder.disconnect(); source.disconnect(); stream.getTracks().forEach(t => t.stop());
        const rate = context.sampleRate; await context.close(); setListening(false); capture.current = null;
        if (discard) return;
        const samples = new Int16Array(chunks.reduce((n, c) => n + c.length, 0));
        let offset = 0;
        chunks.forEach(chunk => chunk.forEach(sample => { samples[offset++] = Math.round(Math.max(-1, Math.min(1, sample)) * 32767); }));
        const bytes = new Uint8Array(samples.buffer);
        let binary = '';
        for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        try {
          const result = await request('/voice/transcribe', 'POST', { audio: btoa(binary), sample_rate: rate });
          setPrompt(result.text); commandRef.current?.focus();
        } catch (e) { setError(e.message); }
      };
    } catch (e) { stream?.getTracks().forEach(t => t.stop()); context?.close(); setListening(false); setError(e.message); }
  }

  async function act(path, body) {
    try { await request(path, 'POST', body); setError(''); await refresh(); }
    catch (e) { setError(e.message); }
  }

  async function downloadEvidence(job) {
    try {
      const response = await fetch(`${base}/api/companion/workspaces/${workspace}/jobs/${job.id}/evidence`, {
        headers: { Authorization: `Bearer ${token}`, 'X-Companion-Session': session.current },
      });
      if (!response.ok) throw new Error('Task evidence could not be downloaded. Reconnect and try again.');
      // Preserve server JSON bytes: parsing/re-encoding changes 30.0 to 30 and invalidates its digest.
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a'); link.href = url; link.download = `sentinal-task-${job.id}.json`;
      link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { setError(e.message); }
  }

  return <main className={`companion-center phase-${state.replaceAll(' ', '-')}`}>
    <header className="companion-header"><div><span className="eyebrow">PERSONAL INTELLIGENCE SYSTEM</span><h1>SENTIN<span>AL</span><small>COMPANION</small></h1></div>
      <div className="link-status"><i className={connected ? 'online' : ''} />{connected ? 'LOCAL LINK ESTABLISHED' : 'CONNECT YOUR COMPANION'}</div>
      <button className="stop-button" onClick={stop}>■ Stop <kbd>Esc</kbd></button></header>

    {!connected ? <section className="connect-card"><span className="eyebrow">SECURE LOCAL CONNECTION</span><h2>Your workspace. Your control.</h2>
      <p>Connect to the companion service. No microphone or document collection starts automatically.</p>
      <form onSubmit={e => { e.preventDefault(); connect(); }}><label>Local access token<input aria-label="Local access token" type="password" autoComplete="off" value={token} onChange={e => setToken(e.target.value)} /></label><button>Connect</button></form>
      <p className="muted">Use the token from your companion data folder. The desktop application connects automatically.</p></section> : <>
      <div className="companion-grid">
        <aside className="workspace-rail"><span className="eyebrow">YOUR WORKSPACES</span>
          {workspaces.map(w => <button key={w.id} className={`workspace-button ${workspace === w.id ? 'selected' : ''}`} onClick={() => { setWorkspace(w.id); setJobs([]); localStorage.setItem('sentinal-workspace', w.id); }}><span>◈</span><div>{w.name}<small>{w.ai.mode} · {w.proactive ? 'preparation on' : 'preparation paused'}</small></div></button>)}
          <button className="subtle" onClick={() => edit()}>+ Add workspace</button>
          <nav aria-label="Companion views">{[['missions', '◎', 'Missions'], ['inbox', '◇', `Prepared for you${inbox.length ? ` · ${inbox.length}` : ''}`], ['memory', '▤', 'Memory']].map(([key, icon, label]) => <button className={view === key ? 'selected' : ''} key={key} onClick={() => setView(key)}>{icon} {label}</button>)}</nav>
          <div className="rail-bottom"><span className="eyebrow">AI MODE</span><strong>{currentConfig?.ai.mode || 'Select a workspace'}</strong><p>{currentConfig?.ai.share_content ? 'Cloud sharing enabled for this workspace. Cloud requests require review.' : 'Cloud content sharing is off.'}</p>
            {currentConfig && <button onClick={() => edit(currentConfig)}>Workspace settings</button>}
            <details><summary>Daily-use pilot</summary><p>Optional seven-day observation. Only local task timings and your usefulness ratings are counted.</p>
              {pilot.status === 'not_started' ? <button disabled={!workspace} onClick={() => act(`/workspaces/${workspace}/pilot/start`)}>Start seven-day pilot</button> : <><p>{pilot.status} · {Math.floor((pilot.elapsed_seconds || 0) / 86400)} of 7 days</p><p>{pilot.tasks} tasks · {pilot.useful}/{pilot.rated} rated useful</p></>}
            </details><details><summary>Connection details</summary><button onClick={async () => { try { setDiagnostics(await request('/dependencies')); } catch (e) { setError(e.message); } }}>Check available models and voice</button><pre>{JSON.stringify(diagnostics, null, 2)}</pre></details></div>
        </aside>

        <section className="mission-stage">
          <div className="intelligence-core" aria-label={`Companion ${state}`}><div className="orbital orbit-one" /><div className="orbital orbit-two" /><div className="core-glow"><span>◈</span></div><span className="core-caption">{state.toUpperCase()}</span></div>
          <div className="stage-heading"><span className="eyebrow">{currentConfig?.name || 'WELCOME'}</span><h2>{view === 'missions' ? 'What shall we work on?' : view === 'inbox' ? 'Prepared for your next move.' : view === 'memory' ? 'Continuity you can inspect.' : editing ? 'Workspace settings.' : 'Choose a folder.'}</h2></div>

          {view === 'setup' ? <form className="workspace-form" onSubmit={saveWorkspace}>
            <label>Workspace folder<span className="folder-row"><input aria-label="Workspace folder" placeholder="D:\Projects\MyProject" required value={draft.root} onChange={e => setDraft({ ...draft, root: e.target.value })} />
              {window.electronAPI?.chooseFolder && <button type="button" onClick={chooseFolder}>Browse…</button>}</span></label>
            <details open={editing}><summary>More settings (optional)</summary>
              <div className="field-pair"><label>Name <small>Optional. Taken from the folder.</small><input value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} /></label><label>Workspace ID <small>Optional.</small><input pattern="[a-zA-Z0-9_\-]{1,64}" value={draft.id} onChange={e => setDraft({ ...draft, id: e.target.value })} /></label></div>
              <label>Selected documents <small>One relative path per line. Only these documents are read. Left empty, the text documents at the top of the folder are chosen.</small><textarea aria-label="Selected documents" placeholder={'notes.md\npapers/paper.pdf'} value={draft.documents.join('\n')} onChange={e => setDraft({ ...draft, documents: lines(e.target.value) })} /></label>
              <details><summary>Applications, files and pages to open</summary><label>Application executable paths<textarea value={apps} onChange={e => setApps(e.target.value)} /></label><label>Files within this workspace<textarea value={files} onChange={e => setFiles(e.target.value)} /></label><label>HTTPS pages<textarea value={urls} onChange={e => setUrls(e.target.value)} /></label></details>
              <details><summary>Approved project checks</summary><p>Selected project code runs with your user account. Choose code you trust. Every run requires approval.</p><label>Python executable<input value={python} onChange={e => setPython(e.target.value)} placeholder="Absolute path to python.exe" /></label><label>Check scripts or supported modules<small>One per line, e.g. checks.py or -m pytest tests/</small><textarea value={scripts} onChange={e => setScripts(e.target.value)} /></label><label>Expected output files · optional<small>One relative path per check line. A successful exit with a missing file is a failed task. A blank line skips the file check.</small><textarea aria-label="Expected output files" placeholder={'reports/result.txt'} value={outputs} onChange={e => setOutputs(e.target.value)} /></label></details>
              <div className="field-pair"><label>AI mode<select value={draft.ai.mode} onChange={e => setDraft({ ...draft, ai: { ...draft.ai, mode: e.target.value } })}><option value="hybrid">Hybrid</option><option value="offline">Offline</option><option value="cloud">Cloud-led</option></select></label><label>Installed local model<input value={draft.ai.local_model || ''} onChange={e => setDraft({ ...draft, ai: { ...draft.ai, local_model: e.target.value } })} placeholder="Model name from your local installation" /></label></div>
              <details><summary>Optional cloud reasoning and spending</summary><p>Hosted reasoning currently uses Groq. Set the credential in the backend environment, never here.</p><label>Cloud model<input value={draft.ai.cloud_model || ''} onChange={e => setDraft({ ...draft, ai: { ...draft.ai, cloud_model: e.target.value } })} /></label>
                <label className="check-label"><input type="checkbox" checked={draft.ai.share_content} onChange={e => setDraft({ ...draft, ai: { ...draft.ai, share_content: e.target.checked } })} />Allow selected question and document excerpts to be shared</label>
                <label className="check-label"><input type="checkbox" checked={draft.ai.prefer_cloud} onChange={e => setDraft({ ...draft, ai: { ...draft.ai, prefer_cloud: e.target.checked } })} />Prefer hosted reasoning in hybrid mode</label>
                {[['daily_budget_usd', 'Daily spending limit (USD)'], ['input_usd_per_million', 'Input price per million tokens (USD)'], ['output_usd_per_million', 'Output price per million tokens (USD)']].map(([key, label]) => <label key={key}>{label}<input type="number" step="0.001" min="0" max="1000" value={draft.ai[key]} onChange={e => setDraft({ ...draft, ai: { ...draft.ai, [key]: Number(e.target.value) } })} /></label>)}</details>
              <label className="check-label"><input type="checkbox" checked={draft.proactive} onChange={e => setDraft({ ...draft, proactive: e.target.checked })} />Prepare change notices for selected documents while the companion is running</label>
            </details>
            <button className="primary">Save workspace</button></form> : view === 'missions' ? <>
            {!jobs.length && <div className="suggestions">{['Resume my project', 'Compare my selected documents', 'Where did I stop?'].map(text => <button key={text} disabled={!workspace} onClick={() => send(text)}>{text}<span>↗</span></button>)}</div>}
            <div className="mission-feed" aria-live="polite">{jobs.map(job => <article className={`mission-card status-${job.state}`} key={job.id}><div className="card-top"><span>{job.state.replaceAll('_', ' ')}</span><time>{new Date(job.created * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time></div><h3>{job.prompt}</h3>
              <div className="plan-tools">{job.plan.actions.map((a, i) => <span key={i}>{i + 1}. {a.tool}</span>)}</div>
              {job.state === 'needs_approval' && <div className="approval"><p>Review this exact plan. It expires after five minutes; changed sources require a new request.</p><details><summary>Review actions and shared content</summary><pre>{JSON.stringify(job.plan.actions, null, 2)}</pre></details><button onClick={() => act(`/workspaces/${workspace}/jobs/${job.id}/approve`, { plan_hash: job.plan.hash })}>Approve this plan</button><button className="subtle" onClick={() => act(`/workspaces/${workspace}/jobs/${job.id}/cancel`)}>Decline</button></div>}
              {job.result.results?.some(r => r.tool === 'answer') && <p className="muted">AI-generated response · claims are unverified. This response is not proof that a desktop action happened.</p>}
              {job.result.summary && <div className="result-text">{job.result.summary}</div>}
              {job.result.steps?.length > 0 && <details><summary>Execution record · {job.result.steps.length} steps</summary><ol>{job.result.steps.map(step => <li key={step.sequence}>{step.tool} · {step.state}{step.finished && step.started ? ` · ${(step.finished - step.started).toFixed(2)}s` : ''}</li>)}</ol><p className="muted">Interrupted effects remain uncertain. Captured output and file checks are included in the task evidence.</p></details>}
              {!activeStates.has(job.state) && <details><summary>Task evidence</summary><p className="muted">Includes the approved plan, observed outcomes and check output. Review selected content before sharing.</p><button onClick={() => downloadEvidence(job)}>Download task evidence</button></details>}
              {job.result.results?.some(r => r.passages?.length) && <details><summary>Source evidence</summary>{job.result.results.flatMap(r => r.passages || []).map((p, i) => <blockquote key={i}><strong>[{p.id}] {p.source} · {p.page ? `page ${p.page}` : `line ${p.line}`}</strong><p>{p.text}</p><small>SHA256 {p.sha256}</small></blockquote>)}</details>}
              {!activeStates.has(job.state) && pilot.status !== 'not_started' && <div className="inline-actions"><button onClick={() => act(`/workspaces/${workspace}/jobs/${job.id}/feedback`, { useful: true })}>Useful</button><button onClick={() => act(`/workspaces/${workspace}/jobs/${job.id}/feedback`, { useful: false })}>Needs work</button></div>}
              {job.state === 'running' && <button className="subtle" onClick={() => act(`/workspaces/${workspace}/jobs/${job.id}/cancel`)}>Stop this task</button>}
            </article>)}</div></> : view === 'inbox' ? <div className="mission-feed"><p className="muted">Selected-source changes only. Suggestions do not execute actions.</p><div className="inline-actions"><button disabled={!currentConfig?.proactive} onClick={() => act(`/workspaces/${workspace}/scan`)}>Check selected sources now</button>{currentConfig && <button onClick={async () => { const updated = { ...currentConfig, proactive: !currentConfig.proactive }; await request(`/workspaces/${workspace}`, 'PUT', updated); setWorkspaces(await request('/workspaces')); }}>{currentConfig.proactive ? 'Pause preparation' : 'Resume preparation'}</button>}</div>
            {!inbox.length && <div className="empty-state">Your inbox is quiet.</div>}{inbox.map(item => <article className="mission-card" key={item.id}><span className="eyebrow">SOURCE UPDATE</span><p>{item.content}</p><div className="inline-actions"><button onClick={() => send('Compare my selected documents')}>Prepare briefing</button><button onClick={() => act(`/workspaces/${workspace}/inbox/${item.id}/snooze`)}>Snooze 1 hour</button><button onClick={() => act(`/workspaces/${workspace}/inbox/${item.id}/dismiss`)}>Dismiss</button></div></article>)}</div> : <div className="mission-feed">
            <form className="memory-form" onSubmit={async e => { e.preventDefault(); try { await request(`/workspaces/${workspace}/memory`, 'PUT', { content: note, category: 'project', id: noteId }); setNote(''); setNoteId(null); await refresh(); } catch (ex) { setError(ex.message); } }}><label>{noteId ? 'Correct this memory' : 'Remember for this workspace'}<textarea required maxLength="12000" value={note} onChange={e => setNote(e.target.value)} /></label><button disabled={!workspace}>{noteId ? 'Save correction' : 'Remember'}</button></form>
            {memory.map(item => <article key={item.id} className="mission-card"><span className="eyebrow">{item.category} · {item.verified ? 'observed result' : 'recorded, unverified'}</span><p className="result-text">{item.content}</p><small>{item.source} · {new Date(item.updated * 1000).toLocaleString()}</small><div className="inline-actions"><button onClick={() => { setNote(item.content); setNoteId(item.id); }}>Correct</button><button onClick={async () => { await request(`/workspaces/${workspace}/memory/${item.id}`, 'DELETE'); refresh(); }}>Forget</button></div></article>)}</div>}
        </section>
        <aside className="context-rail"><span className="eyebrow">CURRENT MISSION</span><h3>{active?.prompt || 'Standing by.'}</h3><p>{active ? active.state.replaceAll('_', ' ') : 'Ready when you are.'}</p><div className="context-divider" /><span className="eyebrow">NEXT ACTION</span><p>{active?.state === 'needs_approval' ? 'Your review is required.' : active?.plan.actions[active?.result.results?.length || 0]?.tool || 'Choose a workspace and tell me your goal.'}</p><div className="context-divider" /><span className="eyebrow">YOUR CONTROL</span><p>Local memory. Explicit sources. Visible actions.</p><label className="check-label"><input type="checkbox" checked={voiceReply} onChange={e => setVoiceReply(e.target.checked)} />Spoken replies · local voice</label><p className="muted">Microphone {listening ? 'recording · 8 second limit' : 'off'}. Audio is not retained. Review transcripts before sending.</p></aside>
      </div>
      <footer className="command-dock"><form onSubmit={e => { e.preventDefault(); send(); }}><span className="command-chevron">›</span><input ref={commandRef} aria-label="Command" placeholder={workspace ? 'Tell me what you want to do…' : 'Add a workspace to begin…'} maxLength="2000" value={prompt} onChange={e => setPrompt(e.target.value)} disabled={!workspace} /><button type="button" className={listening ? 'recording' : ''} aria-label={listening ? 'Finish recording' : 'Record voice command'} onClick={microphone} disabled={!workspace}>{listening ? '■ Mic on' : '◉ Voice'}</button><button className="primary" disabled={!workspace || !prompt.trim() || sending}>Send ↗</button></form><small>Ctrl + Space to focus · Esc to stop · {currentConfig?.ai.mode || 'hybrid'} intelligence · Pilot: {pilot.status}</small></footer>
    </>}
    {error && <div className="companion-error" role="alert"><span>{error}</span><button aria-label="Dismiss error" onClick={() => setError('')}>×</button></div>}
  </main>;
}
