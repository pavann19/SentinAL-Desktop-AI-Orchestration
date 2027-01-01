import { useEffect, useState } from 'react';
import useSystemStore from '../../store/useSystemStore';

/* ═══════════════════════════════════════════════════
   ACTIVE TASK PANEL — Center Bottom
   Shows what is really happening: the steps reported by
   the backend and the time taken so far. No estimates.
   ═══════════════════════════════════════════════════ */

const COLORS = { executing: 'var(--stark-cyan)', completed: 'var(--stark-green)', failed: 'var(--stark-red)' };
const LABELS = { executing: 'Working', completed: 'Done', failed: 'Did not finish' };

function Elapsed({ since, until }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (until) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(timer);
  }, [until]);
  return <span>{Math.max(0, Math.round(((until || now) - since) / 1000))}s</span>;
}

export default function TaskPanel() {
  const { currentTask, taskStatus, taskSteps, taskStartedAt, taskEndedAt } = useSystemStore();
  if (!currentTask) return null;

  const color = COLORS[taskStatus] || COLORS.executing;
  const working = taskStatus === 'executing';
  const shown = taskSteps.slice(-4);

  return (
    <div className="active-task-panel" role="status" style={{ display: 'block', borderColor: color }}>
      <div className="task-name">{currentTask}</div>
      <div className={`linear-bar ${working ? 'is-working' : ''}`}>
        <div className="linear-fill" style={{ width: working ? undefined : '100%', background: color, boxShadow: `0 0 10px ${color}` }} />
      </div>
      {shown.length > 0 && (
        <ul className="task-steps">
          {shown.map((step, index) => {
            const current = working && index === shown.length - 1;
            return <li key={step.id} className={current ? 'is-current' : ''}><span>{current ? '▸' : '✓'}</span>{step.text}</li>;
          })}
        </ul>
      )}
      <div className="task-foot">
        <span style={{ color }}>{LABELS[taskStatus] || LABELS.executing}</span>
        <span>{working && 'Esc to stop · '}<Elapsed since={taskStartedAt} until={taskEndedAt} /></span>
      </div>
    </div>
  );
}
