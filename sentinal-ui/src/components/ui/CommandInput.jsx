import { useState, useRef, useEffect, useCallback } from 'react';
import useSystemStore from '../../store/useSystemStore';

/* ═══════════════════════════════════════════════════
   COMMAND BOX — always there, bottom centre
   Click it, press "/", or call the window up: then type.
   ↑/↓ recalls earlier commands, Tab completes a suggestion.
   ═══════════════════════════════════════════════════ */

const EXAMPLES = [
  'Brief me', 'My goals', 'What is on my calendar today', 'Show my past answers', 'What did you tell me about ',
  'Summarize my screen', 'Read my clipboard', 'Remind me to ', 'Find my ', 'Research ', 'Compare ', 'Plan my day: ',
  'Help me prepare for ', 'Convert 5 miles to km', 'EMI on 5 lakh at 9% for 5 years', 'How many days until ',
  'AI status', 'Which questions are waiting', 'System status', 'Weather tomorrow', 'What can you do',
];

/** Earlier commands first, then examples; both only when they contain what was typed. */
function suggest(typed, history) {
  const text = typed.trim().toLowerCase();
  if (!text) return [];
  const pool = [...[...history].reverse(), ...EXAMPLES];
  const matches = pool.filter((item) => item.toLowerCase().includes(text) && item.trim().toLowerCase() !== text);
  return [...new Set(matches)].slice(0, 5);
}

const TYPING = ['INPUT', 'TEXTAREA', 'SELECT'];

export default function CommandInput({ onCommand }) {
  const { commandHistory, rememberCommand, wsStatus, confirmationPending, settingsOpen } = useSystemStore();
  const [place, setPlace] = useState(null); // position in the history while using ↑/↓
  const [value, setValue] = useState('');
  const [focused, setFocused] = useState(false);
  const inputRef = useRef(null);
  const online = wsStatus.agent === 'connected';

  useEffect(() => {
    inputRef.current?.focus();
    const focus = () => inputRef.current?.focus();
    window.electronAPI?.on?.('window:focus-input', focus);
    return () => window.electronAPI?.removeAllListeners?.('window:focus-input');
  }, []);

  // "/" or Enter from anywhere goes to the box, unless something else is using the key.
  useEffect(() => {
    const handleKey = (e) => {
      if (confirmationPending || settingsOpen || TYPING.includes(e.target.tagName) || e.ctrlKey || e.altKey || e.metaKey) return;
      if (e.key === '/' || (e.key === 'Enter' && e.target.tagName !== 'BUTTON')) {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [confirmationPending, settingsOpen]);

  const submit = useCallback(() => {
    const cmd = value.trim();
    if (!cmd) return;
    // What was typed stays in the box when it could not be sent.
    if (onCommand(cmd) === false) {
      useSystemStore.getState().addNotification('Not connected yet. Your text is still here.', 'warn');
      return;
    }
    rememberCommand(cmd);
    setValue('');
    setPlace(null);
  }, [value, onCommand, rememberCommand]);

  const handleKeyDown = (e) => {
    if (e.key === 'Escape' && value) {
      e.preventDefault(); // clears the box first; a second Escape stops or closes
      setValue('');
      setPlace(null);
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      e.preventDefault();
      if (!commandHistory.length) return;
      const next = (place ?? commandHistory.length) + (e.key === 'ArrowUp' ? -1 : 1);
      if (next >= commandHistory.length) {
        setPlace(null);
        setValue('');
      } else if (next >= 0) {
        setPlace(next);
        setValue(commandHistory[next]);
      }
    } else if (e.key === 'Tab' && !e.shiftKey) {
      const [first] = suggest(value, commandHistory);
      if (first) {
        e.preventDefault();
        setValue(first);
      }
    } else if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  };

  const suggestions = focused && place === null ? suggest(value, commandHistory) : [];

  return (
    <div className={`cmd-line ${focused ? 'is-focused' : ''}`}>
      {suggestions.length > 0 && (
        <div className="cmd-suggestions">
          {suggestions.map((item) => (
            <button type="button" key={item} onMouseDown={(e) => e.preventDefault()} onClick={() => { setValue(item); inputRef.current?.focus(); }}>{item}</button>
          ))}
          <span>Tab completes · ↑ earlier commands</span>
        </div>
      )}
      <input
        ref={inputRef}
        type="text"
        aria-label="Ask or tell SentinAL"
        placeholder={online ? 'Ask or tell me anything' : 'Connecting...'}
        value={value}
        onChange={(e) => { setValue(e.target.value); setPlace(null); }}
        onKeyDown={handleKeyDown}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        spellCheck="false"
        autoComplete="off"
        className="cmd-input"
      />
      <button type="button" className="cmd-send" disabled={!value.trim()} onClick={submit}>Send</button>
    </div>
  );
}
