/* ═══════════════════════════════════════════════════════════════
   APPROVAL — blocks the screen until the user answers.
   Nothing has run yet; Escape, "Don't do it" or a click outside refuses.
   ═══════════════════════════════════════════════════════════════ */

import { useEffect, useRef } from 'react';
import useSystemStore from '../../store/useSystemStore';
import { sendConfirmation } from '../../services/wsService';

function Dialog() {
  const { confirmationCommand, confirmationToken, confirmationSummary, resolveConfirmation } = useSystemStore();
  const box = useRef(null);

  // Focus leaves the command box, but lands on no button: a key typed too late must not decide.
  useEffect(() => { box.current?.focus(); }, []);

  const approve = () => {
    if (sendConfirmation(confirmationToken, true)) resolveConfirmation();
  };
  const refuse = () => {
    sendConfirmation(confirmationToken, false);
    resolveConfirmation();
  };

  return (
    <div className="confirm-backdrop" onClick={(e) => { if (e.target === e.currentTarget) refuse(); }}>
      <section id="confirmation-dialog" ref={box} tabIndex={-1} className="confirm-box" role="alertdialog" aria-modal="true" aria-labelledby="approval-title"
        onKeyDown={(e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); refuse(); } }}>
        <h2 id="approval-title">Shall I do this?</h2>
        <div className="confirm-box-what">
          {(confirmationSummary || confirmationCommand || '').replace(/\s*Resend the same request[^.]*\./, '')}
        </div>
        <p>Nothing has happened yet. Your approval counts once, for this only.</p>
        <footer>
          <button type="button" id="confirm-deny-btn" onClick={refuse}>Don&apos;t do it</button>
          <button type="button" id="confirm-approve-btn" onClick={approve}>Approve</button>
        </footer>
      </section>
    </div>
  );
}

export default function ConfirmationDialog() {
  const pending = useSystemStore((s) => s.confirmationPending);
  const token = useSystemStore((s) => s.confirmationToken);
  return pending ? <Dialog key={token} /> : null;
}
