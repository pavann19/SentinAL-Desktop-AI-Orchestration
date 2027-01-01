import { useEffect, useRef } from 'react';
import useSystemStore from '../../store/useSystemStore';

/* ═══════════════════════════════════════════════════
   ACTIVITY — Bottom Right
   ═══════════════════════════════════════════════════ */

export default function Terminal() {
  const { bootPhase, logs } = useSystemStore();
  const scrollRef = useRef(null);
  const atEnd = useRef(true); // new lines don't pull the reader away from an earlier one
  const awake = bootPhase === 'done';
  const booted = bootPhase === 'done' || bootPhase === 'spinup' || bootPhase === 'fiery' || bootPhase === 'flash';

  useEffect(() => {
    if (scrollRef.current && atEnd.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [logs]);

  const typeColors = {
    info: 'var(--stark-cyan)',
    warn: 'var(--stark-gold)',
    crit: 'var(--stark-red)',
    success: 'var(--stark-green)',
  };

  return (
    <div className={`hud-corner bottom-right ${awake ? 'sys-awake' : ''}`} id="panel-br" style={{ opacity: booted ? undefined : 0, pointerEvents: booted ? undefined : 'none', transition: 'opacity 0.8s ease' }}>
      <div className="hud-panel group" style={{ textAlign: 'left' }}>
        <div className="bracket bracket-br" />
        <div className="bracket bracket-tl" />

        <h2 className="hud-title">Activity</h2>

        <div
          ref={scrollRef}
          className="hud-scroll"
          tabIndex={0}
          onScroll={(e) => { const el = e.currentTarget; atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }}
          style={{
            fontFamily: 'var(--font-data)',
            fontSize: '0.75rem',
            opacity: 0.85,
            lineHeight: 1.4,
            height: '220px',
            overflowY: 'auto',
          }}
        >
          {logs.map((log) => (
            <div key={log.id} style={{
              marginBottom: '10px',
              borderLeft: '2px solid var(--stark-cyan-dim)',
              paddingLeft: '8px',
            }}>
              <div style={{ fontWeight: 'bold', color: '#fff', marginBottom: '2px' }}>[{log.tag}]</div>
              <div style={{
                wordWrap: 'break-word',
                color: typeColors[log.type] || typeColors.info,
                textShadow: log.type !== 'info' ? `0 0 5px ${typeColors[log.type]}` : 'none',
                whiteSpace: 'pre-wrap',
              }}>
                {log.text}
              </div>
            </div>
          ))}
          {logs.length === 0 && (
            <div style={{ color: 'var(--stark-cyan-dim)', fontStyle: 'italic' }}>Nothing yet</div>
          )}
        </div>
      </div>
    </div>
  );
}
