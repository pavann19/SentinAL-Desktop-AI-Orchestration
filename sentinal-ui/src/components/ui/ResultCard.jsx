import { useState } from 'react';
import useSystemStore from '../../store/useSystemStore';
import { sendCommand, sendInterrupt } from '../../services/wsService';
import './ResultCard.css';

/* ═══════════════════════════════════════════════════
   RESULT CARD — Centre
   The conclusion is spoken; the rest is here to look at.
   Content comes from agentic_core/presentation.py.
   ═══════════════════════════════════════════════════ */

function Point({ item }) {
  return (
    <li>
      {item.label && <strong>{item.label}</strong>}
      <span>{item.text}</span>
    </li>
  );
}

function Timeline({ block, live }) {
  const total = block.items.length;
  const next = block.items.findIndex((item) => !item.done);
  return (
    <section className="result-timeline">
      <div className="result-goal">
        <span>{block.title}</span>
        <span className="result-dim">{block.done} of {total} done, due {block.due}</span>
      </div>
      <div className="result-bar"><div style={{ width: `${total ? (block.done / total) * 100 : 0}%` }} /></div>
      <ol>
        {block.items.map((item, index) => (
          <li key={index} className={`${item.done ? 'is-done' : ''} ${item.late ? 'is-late' : ''} ${index === next ? 'is-next' : ''}`}>
            {live && !item.done && item.who === 'user' ? (
              <button type="button" className="result-check" aria-label={`Mark as done: ${item.what}`} title="Mark as done"
                onClick={() => sendCommand(`I've finished ${item.what}`)} />
            ) : <span className="result-mark">{item.done ? '✓' : index === next ? '▸' : '·'}</span>}
            <span className={`result-who ${item.who === 'user' ? 'is-you' : ''}`}>{item.who === 'user' ? 'YOU' : 'JARVIS'}</span>
            <span className="result-what">{item.what}</span>
            <span className="result-when">{item.late ? 'Late: ' : ''}{item.when}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Block({ block, live }) {
  if (block.kind === 'timeline') return <Timeline block={block} live={live} />;
  if (block.kind === 'heading') return <h3>{block.items[0]}</h3>;
  if (block.kind === 'table') {
    const [head, ...rows] = block.items;
    return (
      <div className="result-table">
        <table>
          <thead><tr>{head.map((cell, i) => <th key={i}>{cell}</th>)}</tr></thead>
          <tbody>{rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
        </table>
      </div>
    );
  }
  const List = block.kind === 'numbers' ? 'ol' : 'ul';
  return <List className="result-points">{block.items.map((item, i) => <Point key={i} item={item} />)}</List>;
}

export default function ResultCard() {
  const { results, resultIndex, resultOpen, state, currentTask, closeResult, openResult, stepResult } = useSystemStore();
  const [copied, setCopied] = useState(null);
  const card = results[resultIndex];
  if (!card) return null;
  if (!resultOpen) {
    return currentTask ? null : <button type="button" className="result-reopen" onClick={openResult}>Show last answer</button>;
  }

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(card.text || card.headline);
      setCopied(card.id);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      useSystemStore.getState().addNotification('Could not copy the answer', 'warn');
    }
  };
  const isLatest = resultIndex === results.length - 1;
  // "Read it all" and "Yes" refer to the newest answer, so older cards don't offer them.
  const actions = isLatest ? card.actions || [] : [];

  return (
    <article
      className="result-card"
      aria-live="polite"
      // Enter opens the command line everywhere else; here it presses the focused button.
      onKeyDown={(e) => { if (e.key === 'Enter' && e.target.tagName === 'BUTTON') e.stopPropagation(); }}
    >
      <header>
        <span className="result-title">{card.title}</span>
        {results.length > 1 && (
          <span className="result-pages">
            <button type="button" aria-label="Previous answer" disabled={resultIndex === 0} onClick={() => stepResult(-1)}>‹</button>
            {resultIndex + 1}/{results.length}
            <button type="button" aria-label="Next answer" disabled={isLatest} onClick={() => stepResult(1)}>›</button>
          </span>
        )}
        <button type="button" aria-label="Close" onClick={closeResult}>✕</button>
      </header>
      <p className="result-headline">{card.headline}</p>
      {card.note && <p className="result-dim">{card.note}</p>}
      {card.blocks?.length > 0 && (
        <div className="result-body">{card.blocks.map((block, i) => <Block key={i} block={block} live={isLatest} />)}</div>
      )}
      <footer>
        {actions.map((action) => (
          <button type="button" key={action.label} onClick={() => sendCommand(action.say)}>{action.label}</button>
        ))}
        <button type="button" onClick={copy}>{copied === card.id ? 'Copied' : 'Copy'}</button>
        {state === 'speaking' && <button type="button" className="is-stop" onClick={sendInterrupt}>Stop talking</button>}
      </footer>
    </article>
  );
}
