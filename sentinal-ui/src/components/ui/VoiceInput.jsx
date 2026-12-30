import { useEffect, useRef, useState } from 'react';
import useSystemStore from '../../store/useSystemStore';
import { beginManualVoiceCapture, sendCommand, sendVoiceClip } from '../../services/wsService';

export default function VoiceInput() {
  const booted = useSystemStore(s => s.booted);
  const [opened, setOpened] = useState(false);
  const [recording, setRecording] = useState(false);
  const [clip, setClip] = useState(null);
  const [text, setText] = useState('');
  const [status, setStatus] = useState('Local first. Clips expire after 60 seconds.');
  const [devices, setDevices] = useState([]);
  const [selectedDevice, setSelectedDevice] = useState('');
  const active = useRef(null);
  const requestId = useRef(null);
  const stopping = useRef(false);
  const starting = useRef(false);

  useEffect(() => {
    const receive = ({ detail }) => {
      if (detail.request_id !== requestId.current) return;
      setText((detail.text || '').replace(/^(?:hey[\s,]+)?jarvis[\s,.!:;-]*/i, ''));
      setStatus(detail.error || `${detail.provider}: ${detail.request_ms} ms. Review before submitting.`);
    };
    window.addEventListener('sentinal-voice-transcript', receive);
    return () => {
      window.removeEventListener('sentinal-voice-transcript', receive);
      const rec = active.current;
      if (rec) { clearTimeout(rec.timer); rec.stream.getTracks().forEach(t => t.stop()); rec.context.close(); }
    };
  }, []);

  useEffect(() => {
    if (!clip) return;
    const timer = setTimeout(() => { setClip(null); setText(''); requestId.current = null;
      setStatus('Clip expired. Record again.'); }, 60000);
    return () => clearTimeout(timer);
  }, [clip]);

  const transcribe = (data, provider) => {
    const id = crypto.randomUUID();
    requestId.current = id;
    setText('');
    setStatus(provider === 'google' ? 'Sending this clip to Google in the EU…' : 'Recognizing locally…');
    if (!sendVoiceClip(data, 16000, provider, id)) setStatus('Agent connection unavailable.');
  };

  const stop = async () => {
    const rec = active.current;
    if (!rec || stopping.current) return;
    stopping.current = true;
    active.current = null;
    clearTimeout(rec.timer);
    rec.node.disconnect(); rec.source.disconnect();
    rec.stream.getTracks().forEach(t => t.stop());
    await rec.context.close();
    setRecording(false);
    try {
      const count = rec.chunks.reduce((n, chunk) => n + chunk.length, 0);
      if (!count) throw new Error('No microphone audio received.');
      const offline = new OfflineAudioContext(1, Math.ceil(count * 16000 / rec.rate), 16000);
      const buffer = offline.createBuffer(1, count, rec.rate);
      let offset = 0;
      for (const chunk of rec.chunks) { buffer.copyToChannel(chunk, 0, offset); offset += chunk.length; }
      rec.chunks = [];
      const source = offline.createBufferSource(); source.buffer = buffer; source.connect(offline.destination); source.start();
      const rendered = await offline.startRendering();
      const samples = rendered.getChannelData(0);
      const bytes = new Uint8Array(samples.length * 2);
      const view = new DataView(bytes.buffer);
      samples.forEach((v, i) => view.setInt16(i * 2, Math.round(Math.max(-1, Math.min(1, v)) * 32767), true));
      let binary = '';
      for (const byte of bytes) binary += String.fromCharCode(byte);
      const data = btoa(binary);
      setClip(data); transcribe(data, 'local');
    } catch (error) { setStatus(error.message); }
    stopping.current = false;
  };

  const start = async () => {
    if (active.current || stopping.current || starting.current) return;
    starting.current = true;
    setClip(null); setText(''); setStatus('Requesting microphone permission…');
    let stream, context;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1,
        ...(selectedDevice ? { deviceId: { exact: selectedDevice } } : {}),
        echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      const inputs = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'audioinput');
      setDevices(inputs);
      if (!selectedDevice) setSelectedDevice(stream.getAudioTracks()[0].getSettings().deviceId || '');
      context = new AudioContext();
      await context.audioWorklet.addModule('/pcm-capture-worklet.js');
      if (!beginManualVoiceCapture()) throw new Error('Agent connection unavailable.');
      const source = context.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(context, 'pcm-capture');
      const chunks = [];
      const rec = { stream, context, source, node, chunks, rate: context.sampleRate, samples: 0 };
      node.port.onmessage = event => {
        if (active.current !== rec) return;
        // A hard sample cap also holds when a background-tab timer is delayed.
        if (rec.samples + event.data.length > rec.rate * 12) { stop(); return; }
        chunks.push(event.data); rec.samples += event.data.length;
      };
      source.connect(node); node.connect(context.destination);
      active.current = rec;
      rec.timer = setTimeout(stop, 12000);
      setRecording(true); setStatus('Recording locally (12 seconds maximum). Hands-free listening pauses for 30 seconds.');
    } catch (error) {
      stream?.getTracks().forEach(t => t.stop()); context?.close(); setStatus(error.message);
    } finally {
      starting.current = false;
    }
  };

  if (!booted) return null;
  return <aside style={{ position: 'fixed', top: 12, left: '50%', transform: 'translateX(-50%)', zIndex: 8000,
    maxWidth: 'min(430px, 95vw)', padding: 12, background: '#07121f', color: '#fff', border: '1px solid #437482' }}>
    <button onClick={() => setOpened(!opened)} aria-expanded={opened}>Voice input · local first</button>
    {opened && <div>
      <p>{status}</p>
      {devices.length > 0 && <label>Microphone <select aria-label="Microphone" disabled={recording}
        value={selectedDevice} onChange={e => setSelectedDevice(e.target.value)}>
        {devices.map((device, i) => <option key={device.deviceId} value={device.deviceId}>{device.label || `Microphone ${i + 1}`}</option>)}
      </select></label>}
      <button disabled={stopping.current} onClick={recording ? stop : start}>{recording ? 'Stop recording' : 'Record command'}</button>
      {clip && !recording && <>
        <p>Google retry uploads only this clip. Google processes its contents; do not send private speech.</p>
        <button onClick={() => transcribe(clip, 'google')}>Send this clip to Google</button>
        <button onClick={() => { setClip(null); setText(''); requestId.current = null; }}>Discard clip</button>
      </>}
      {text && <><label>Review transcript<textarea aria-label="Review transcript" value={text} onChange={e => setText(e.target.value)} /></label>
        <button onClick={() => { if (sendCommand(text)) { setClip(null); setText(''); requestId.current = null; } }}>Submit reviewed command</button></>}
    </div>}
  </aside>;
}
