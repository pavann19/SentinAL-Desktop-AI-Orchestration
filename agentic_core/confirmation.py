# agentic_core/confirmation.py
# Direct-human confirmation channel for T2/T3 actions (P2-5 enforcement, the
# autonomous=False half — the autonomous half is the broker's outright deny in
# capabilities/system/api_wrapper.py::process_command).
#
# When SENTINAL_REQUIRE_CONFIRMATION is on and a direct-human request's plan
# needs confirmation (broker tier T2/T3), process_command returns a
# PendingConfirmation result carrying a one-time token bound to THAT exact
# request. The caller resends the same prompt with the token to proceed.
#
# The store is in-memory on purpose: a half-confirmed irreversible action must
# not survive a restart. Tokens are single-use and expire.

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

CONFIRM_TTL_SECONDS = float(os.getenv("SENTINAL_CONFIRM_TTL_SECONDS", "300"))

# Guarded direct-human actions require a one-time confirmation by default.
# Disabling this switch blocks guarded requests rather than bypassing approval.
REQUIRE_CONFIRMATION = os.getenv(
    "SENTINAL_REQUIRE_CONFIRMATION", "true"
).strip().lower() not in ("0", "false", "no", "")


def has_deferred_arguments(value) -> bool:
    """An unknown future tool result cannot be approved as an exact action value."""
    if isinstance(value, str):
        return bool(re.search(r'\{\{\s*(?:LAST_RESULT|[a-zA-Z0-9_-]+\.result)\s*\}\}', value))
    if isinstance(value, dict):
        return any(has_deferred_arguments(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(has_deferred_arguments(item) for item in value)
    return False


def _request_fingerprint(prompt: str, steps: list) -> str:
    """Bind a one-time token to the original prompt and all executable action fields."""
    from agentic_core.execution_authority import action_fingerprint

    shape = [action_fingerprint(s) for s in steps if isinstance(s, dict)]
    blob = json.dumps({"prompt": prompt.strip(), "steps": shape}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def authority_version() -> str:
    """Invalidate pending grants when authority, tool source or configuration changes."""
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    if getattr(sys, 'frozen', False):
        binary = Path(sys.executable)
        stat = binary.stat()
        digest.update(_binary_hash(str(binary), stat.st_mtime_ns, stat.st_size))
    for directory in ('agentic_core', 'config', 'capabilities'):
        for path in sorted((root / directory).rglob('*.py')):
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    for key in sorted(k for k in os.environ if k.startswith(('SENTINAL_', 'EXECUTOR_', 'CAPABILITY_'))
                      and not any(s in k for s in ('TOKEN', 'KEY', 'SECRET'))):
        digest.update((key + '=' + os.environ[key]).encode())
    return digest.hexdigest()


@lru_cache(maxsize=4)
def _binary_hash(path, mtime, size):
    return hashlib.sha256(Path(path).read_bytes()).digest()


def _plain_action(intent: str, target: str, details: dict) -> str | None:
    """A sentence that states the whole action; None when the full parameters must be shown."""
    extra = set(details) - {"prompt"}
    if intent == "FileDeletionIntent" and target and not extra:
        return f'Delete "{target}" (it goes to the Recycle Bin)'
    if intent == "PersonalSkillIntent" and extra <= {"action", "content"}:
        action, content = details.get("action"), str(details.get("content") or "")
        if action == "use_app" and not content:
            return f'Work inside "{target}" for up to ten minutes: read its window, press its ordinary buttons and type in it'
        if action == "app_risky":
            from capabilities.personal import app_control
            control, _, how = target.partition("|")
            return app_control.describe(control, how, content).capitalize()
        if action in {"start_goal", "revise_goal"}:
            from agentic_core import goals
            try:
                return ("Change the plan of " if action == "revise_goal" else "Take on the goal ") + goals.outline(json.loads(content))
            except (ValueError, KeyError, TypeError):
                return None
    if intent == "ProcessManagementIntent" and details.get("action") == "kill" and target and extra == {"action"}:
        return f'Force "{target}" to stop; unsaved work in it is lost'
    if intent == "GeneralizedOSIntent" and not target and extra == {"actions"} and len(details["actions"]) == 1:
        action = details["actions"][0]
        if action.get("type") == "shell" and not action.get("value") and set(action) <= {"type", "payload", "value"}:
            command = re.fullmatch(r'(mkdir|fsutil file createnew) "([^"]+)"( 0)?', str(action.get("payload", "")))
            if command and (command.group(1) == "mkdir") != bool(command.group(3)):
                kind = "folder" if command.group(1) == "mkdir" else "empty file"
                return f'Create the {kind} "{command.group(2)}"'
    return None


def summarize(steps: list, tier: str, reason: str) -> str:
    """Human-readable 'here is what you are approving' line."""
    parts = []
    for s in steps:
        if not isinstance(s, dict):
            continue
        intent = s.get("intent", "?")
        target = str(s.get("target", "") or "").strip()
        details = {key: value for key, value in s.items()
                   if key not in {"intent", "target", "speech_response", "confidence", "_source_prompt",
                                  "expected_state", "planner_hint", "step_id", "depends_on", "status",
                                  "replan_count", "result", "observation"}}
        plain = _plain_action(intent, target, details)
        if plain:
            parts.append(f"{plain} [{intent}]")
            continue
        parts.append(f"{intent}" + (f" -> {target}" if target else "")
                     + (f" Parameters: {json.dumps(details, ensure_ascii=False, sort_keys=True, default=str)}"
                        if details else ""))
    what = "; ".join(parts) or "this action"
    return (
        f"Confirmation required ({tier}): {what}. {reason} "
        f"Resend the same request with the confirm token to proceed."
    )


@dataclass
class _Pending:
    fingerprint: str
    tier: str
    issued_at: float
    ttl: float = CONFIRM_TTL_SECONDS
    steps: list = field(default_factory=list)
    owner: str = 'local'
    version: str = ''

    def expired(self, now: float) -> bool:
        return now - self.issued_at >= self.ttl


@dataclass
class PendingConfirmations:
    """One-time, TTL-bound confirmation tokens, keyed by token string."""
    _store: dict[str, _Pending] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def issue(self, prompt: str, steps: list, tier: str, *, owner='local', version=None) -> str:
        with self._lock:
            self._gc()
            if len(self._store) >= 100:
                raise RuntimeError('Too many pending confirmations')
            snapshot = copy.deepcopy(steps)
            token = secrets.token_urlsafe(24)
            self._store[token] = _Pending(
                fingerprint=_request_fingerprint(prompt, snapshot), tier=tier,
                issued_at=time.time(), steps=snapshot, owner=owner,
                version=authority_version() if version is None else version,
            )
            return token

    def consume_plan(self, prompt, token, *, owner='local', version=None):
        with self._lock:
            self._gc()
            pending = self._store.get(token or '')
            if pending is None or pending.owner != owner:
                return None
            current = authority_version() if version is None else version
            if pending.version != current or pending.fingerprint != _request_fingerprint(prompt, pending.steps):
                self._store.pop(token, None)
                return None
            self._store.pop(token, None)
            return copy.deepcopy(pending.steps)

    def discard(self, owner: str) -> None:
        """Drop everything one requester has waiting (denied, stopped or disconnected)."""
        with self._lock:
            for token in [t for t, p in self._store.items() if p.owner == owner]:
                self._store.pop(token, None)

    def check_and_consume(self, prompt: str, steps: list, token: str | None) -> bool:
        """True iff `token` was issued for this exact request and is still
        valid; consumes it (single use) on success."""
        with self._lock:
            pending = self._store.get(token or '')
            if pending is None or pending.fingerprint != _request_fingerprint(prompt, steps):
                return False
            return self.consume_plan(prompt, token) is not None

    def _gc(self) -> None:
        with self._lock:
            now = time.time()
            for tok in [t for t, p in self._store.items() if p.expired(now)]:
                self._store.pop(tok, None)

    def pending_count(self) -> int:
        with self._lock:
            self._gc()
            return len(self._store)


# Process-wide store.
pending_confirmations = PendingConfirmations()
