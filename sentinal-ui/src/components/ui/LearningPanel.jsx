import { useEffect, useRef, useState } from 'react';
import './LearningPanel.css';

const BASE = 'http://127.0.0.1:8000/api/learning';
const card = { border: '1px solid #345', padding: 10, marginTop: 10, borderRadius: 6 };
const btn = { padding: '5px 8px', margin: 3, background: '#173042', color: '#d9edf5', border: '1px solid #456', borderRadius: 4 };

export default function LearningPanel() {
  const [open, setOpen] = useState(false);
  const token = useRef('');
  const [data, setData] = useState(null);
  const [topics, setTopics] = useState([]);
  const [findings, setFindings] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [topic, setTopic] = useState({ title: '', url: '', category: 'user', priority: 0, paused: false });
  const [query, setQuery] = useState('');
  const [counts, setCounts] = useState({ capability: 'routing', passed: 0, total: 1 });
  const connected = Boolean(data);

  useEffect(() => {
    if (!open || !connected) return undefined;
    const timer = setInterval(() => {
      fetch(BASE + '/status', { headers: { Authorization: `Bearer ${token.current}` } })
        .then(r => { if (!r.ok) throw new Error('Learning status unavailable'); return r.json(); })
        .then(setData).catch(e => setError(e.message));
    }, 15000);
    return () => clearInterval(timer);
  }, [open, connected]);

  async function api(path, method = 'GET', body) {
    const response = await fetch(BASE + path, {
      method, headers: { Authorization: `Bearer ${token.current}`, 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const value = await response.json();
    if (!response.ok) throw new Error(value.detail || `HTTP ${response.status}`);
    return value;
  }
  async function refresh() {
    const [s, t, f, c, j] = await Promise.all(['/status', '/topics', '/findings?q=' + encodeURIComponent(query), '/candidates', '/jobs'].map(p => api(p)));
    setData(s); setTopics(t); setFindings(f); setCandidates(c); setJobs(j);
  }
  async function action(fn) {
    setBusy(true); setError('');
    try { const result = await fn(); if (result?.blocked) setError(result.blocked); await refresh(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  function topicBody(t) { return { title: t.title, url: t.url, category: t.category, priority: t.priority, paused: Boolean(t.paused) }; }

  return <aside style={{ position: 'fixed', bottom: 18, right: 20, zIndex: 70, color: '#d9edf5', font: '13px system-ui' }}>
    <button style={btn} onClick={() => setOpen(!open)} aria-expanded={open}>Learning · local only</button>
    {open && <section className="sentinal-learning-panel" aria-label="Continuous learning" style={{ width: 'min(650px, 92vw)', maxHeight: '78vh', overflow: 'auto', background: '#09151f', border: '1px solid #456', padding: 16, borderRadius: 8 }}>
      <h2>Research and reviewed improvement</h2>
      <p>Runs while this PC is awake and idle. Web research uses your internet connection. Every code activation requires your approval.</p>
      <label>Local API token <input type="password" autoComplete="off" onChange={e => { token.current = e.target.value; }} placeholder="From .sentinal_token" /></label>
      <button disabled={busy} style={btn} onClick={() => action(refresh)}>Connect / refresh</button>
      {error && <p role="alert" style={{ color: '#ffb0a0' }}>{error}</p>}
      {data && <>
        <div style={card}>
          <strong>{data.mode} · {data.worker.status}</strong>
          <p>Today: {data.usage.jobs}/12 jobs · {Math.round(data.usage.seconds / 60)}/120 active minutes. Research storage: {(data.storage_bytes / 1e6).toFixed(1)} MB / 1,000 MB.</p>
          <p>Idle ≥ 5 min · CPU &lt; 30% · available RAM ≥ 6 GB · one job at a time.</p>
          {data.worker.resources && <p>Current CPU {data.worker.resources.cpu_percent.toFixed(0)}% · available RAM {(data.worker.resources.available_bytes / 1024 ** 3).toFixed(1)} GB · idle {Math.floor(data.worker.resources.idle_seconds)} seconds.</p>}
          {['running', 'paused', 'stopped'].map(mode => <button key={mode} disabled={busy} style={btn} onClick={() => action(() => api('/control', 'POST', { mode }))}>{mode === 'running' ? 'Resume' : mode === 'paused' ? 'Pause' : 'Stop'}</button>)}
          <button style={btn} disabled={busy} onClick={() => action(() => api('/trial', 'POST'))}>Start seven-day observation</button>
          <p>{data.trial.state}. An observation start is not proof of seven-day reliability.</p>
        </div>
        <h3>Research topics</h3>
        <form onSubmit={e => { e.preventDefault(); action(async () => { await api('/topics', 'POST', topic); setTopic({ ...topic, title: '', url: '' }); }); }}>
          <label>Topic <input required maxLength={120} value={topic.title} onChange={e => setTopic({ ...topic, title: e.target.value })} /></label>
          <label>Public HTTPS source <input required type="url" value={topic.url} onChange={e => setTopic({ ...topic, url: e.target.value })} /></label>
          <label>Lane <select value={topic.category} onChange={e => setTopic({ ...topic, category: e.target.value })}>{['user', 'project', 'general'].map(x => <option key={x}>{x}</option>)}</select></label>
          <button style={btn} disabled={busy}>Add topic</button>
        </form>
        {topics.map(t => <div style={card} key={t.id}><strong>{t.title}</strong> · {t.category} · priority {t.priority}
          <button style={btn} disabled={busy} onClick={() => action(() => api(`/topics/${t.id}`, 'PUT', { ...topicBody(t), paused: !t.paused }))}>{t.paused ? 'Resume topic' : 'Pause topic'}</button>
          <button style={btn} disabled={busy || t.priority >= 10} onClick={() => action(() => api(`/topics/${t.id}`, 'PUT', { ...topicBody(t), priority: t.priority + 1 }))}>Prioritize</button>
          <button style={btn} disabled={busy} onClick={() => action(() => api(`/topics/${t.id}`, 'DELETE'))}>Delete</button>
        </div>)}
        <h3>Cited knowledge</h3>
        <form onSubmit={e => { e.preventDefault(); action(async () => setFindings(await api('/findings?q=' + encodeURIComponent(query)))); }}>
          <input aria-label="Search learned knowledge" value={query} onChange={e => setQuery(e.target.value)} /><button style={btn} disabled={busy}>Retrieve sources</button>
        </form>
        {findings.map(f => <article style={card} key={f.id}>
          <p>{f.summary}</p><blockquote>{f.excerpt}</blockquote>
          <a href={f.url} target="_blank" rel="noreferrer">Source</a> · retrieved {new Date(f.retrieved * 1000).toLocaleString()}
          <p>Uncertainty: {f.uncertainty}</p>
          {JSON.parse(f.conflicts).length > 0 && <p>Conflicting source claims retained; review required.</p>}
        </article>)}
        <h3>Code proposals</h3>
        <p>Choose the current source snapshot explicitly. Uncommitted edits are included; secrets and runtime files are excluded.</p>
        <button style={btn} disabled={busy} onClick={() => action(() => api('/snapshot', 'POST'))}>Select current source snapshot</button>
        {data.snapshot && <p>Snapshot: <code>{data.snapshot.fingerprint.slice(0, 16)}</code></p>}
        <form onSubmit={e => { e.preventDefault(); action(() => api('/outcomes', 'POST', [counts])); }}>
          <label>Sanitized development results <select value={counts.capability} onChange={e => setCounts({ ...counts, capability: e.target.value })}>{['voice', 'routing', 'parameter_extraction'].map(x => <option key={x}>{x}</option>)}</select></label>
          <label>Passed <input type="number" min="0" value={counts.passed} onChange={e => setCounts({ ...counts, passed: Number(e.target.value) })} /></label>
          <label>Total <input type="number" min="1" value={counts.total} onChange={e => setCounts({ ...counts, total: Number(e.target.value) })} /></label>
          <button style={btn} disabled={busy}>Save counts only</button>
        </form>
        {candidates.map(c => <article key={c.id} style={card}>
          <strong>{c.state}</strong><p>{c.payload.rationale}</p><p>{c.payload.blocked}</p>
          <details><summary>Review exact diff and evidence</summary><pre style={{ whiteSpace: 'pre-wrap' }}>{c.payload.diff}</pre><pre>{JSON.stringify(c.payload.evidence, null, 2)}</pre><p>{c.payload.evidence_warning}</p></details>
          {!['activated', 'rolled back', 'rejected'].includes(c.state) && <button style={btn} disabled={busy} onClick={() => action(() => api(`/candidates/${c.id}/reject`, 'POST'))}>Reject proposal</button>}
          {['proposed', 'failed'].includes(c.state) && <button style={btn} disabled={busy} onClick={() => action(() => api(`/candidates/${c.id}/test`, 'POST'))}>Test in Windows Sandbox</button>}
          {c.state === 'testing' && <button style={btn} disabled={busy} onClick={() => action(() => api(`/candidates/${c.id}/evidence`, 'POST'))}>Collect test evidence</button>}
          {c.state === 'ready for review' && <button style={btn} disabled={busy} onClick={() => action(() => api(`/candidates/${c.id}/approve`, 'POST', { patch_hash: c.payload.patch_hash, source_hash: c.payload.snapshot.fingerprint }))}>Approve this exact patch</button>}
          {c.state === 'approved' && <button style={btn} disabled={busy} onClick={() => action(() => api(`/candidates/${c.id}/activate`, 'POST'))}>Activate approved patch and restart</button>}
          {c.state === 'activated' && <button style={btn} disabled={busy} onClick={() => action(() => api(`/candidates/${c.id}/rollback`, 'POST'))}>Roll back and restart</button>}
        </article>)}
        <details><summary>Recent jobs</summary>{jobs.map(j => <p key={j.id}>{j.lane} · {j.state} · {j.detail}</p>)}</details>
      </>}
    </section>}
  </aside>;
}
