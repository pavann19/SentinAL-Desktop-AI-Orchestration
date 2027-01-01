"""Short-term conversation: recent turns, and what "it" or "again" refers to.

Only the user's own words are used to rewrite a follow-up into a full request. Replies can
contain text from the web or the screen, so they never influence what gets executed."""
from __future__ import annotations

import re
import threading
import time
from collections import deque

WINDOW_SECONDS = 600
_turns: deque = deque(maxlen=12)
_lock = threading.Lock()

_FOLLOW_UP = re.compile(r"^(?:and|what about|how about|also|now)\b|\b(?:it|that|them|those|he|she|they|him|her|his|their|there)\b",
                        re.IGNORECASE)
_AGAIN = re.compile(r"(?:do (?:that|it) again|again|repeat that|once more|one more time)[.!]?", re.IGNORECASE)
_MORE = re.compile(r"(?:yes|yeah|yep|sure|ok(?:ay)?|please do|go on|yes please|go ahead|elaborate)[.!]?", re.IGNORECASE)


def record(request: str, reply: str, *, private: bool = False, meaning: str = "", personal: bool = False, proposal: str = "") -> None:
    """personal: the reply draws on private text the main model may read. proposal: what the
    assistant offered to do without being asked; "yes" straight after it accepts."""
    with _lock:
        _turns.append({"at": time.time(), "user": request, "meaning": meaning or request,
                       "reply": "(I answered from private text on the user's PC.)" if private else str(reply)[:600],
                       "offer": str(reply).rstrip().endswith("elaborate, Boss?"),
                       "personal": personal, "proposal": proposal, "unasked": bool(proposal) or not meaning and request.startswith("(")})


def recent(limit: int = 6) -> list[dict]:
    oldest = time.time() - WINDOW_SECONDS
    with _lock:
        return [turn for turn in _turns if turn["at"] > oldest][-limit:]


def clear() -> None:
    with _lock:
        _turns.clear()


def accepts_offer(text: str) -> bool:
    """"Yes" straight after "Shall I elaborate, Boss?"."""
    turns = recent(1)
    return bool(turns and turns[0]["offer"] and _MORE.fullmatch(text.strip()))


_YES = re.compile(r"(?:yes|yeah|yep|sure|ok(?:ay)?|please|please do|do it|go ahead|sounds good|yes,? (?:please|do it|go ahead))(?:,? jarvis)?[.! ]*", re.IGNORECASE)
_NO = re.compile(r"(?:no|nope|no,? thanks?(?: you)?|not now|don't|leave it|maybe later|later)(?:,? jarvis)?[.! ]*", re.IGNORECASE)


def answers_proposal(text: str) -> str | None:
    """The offered request when the user accepts it, "" when they decline, None otherwise."""
    turns = recent(1)
    if not turns or not turns[0]["proposal"]:
        return None
    return turns[0]["proposal"] if _YES.fullmatch(text.strip()) else "" if _NO.fullmatch(text.strip()) else None


def resolve(text: str, use_model: bool = True) -> str:
    """The request with its references filled in, or unchanged when it stands on its own."""
    turns = [turn for turn in recent(4) if not turn["unasked"]]
    request = text.strip()
    if not turns or len(request.split()) > 14:
        return text
    if _AGAIN.fullmatch(request):
        return turns[-1]["meaning"]
    if re.fullmatch(r"(?:please\s+)?open it[.!]?", request, re.IGNORECASE):
        from capabilities.personal import files
        if files.last_found:
            return text
    closing = re.fullmatch(r"(?:please\s+)?close (?:it|that)(?: again)?[.!]?", request, re.IGNORECASE)
    if closing:
        for turn in reversed(turns):
            opened = re.search(r"\b(?:open|launch|start|run)\s+(?:the\s+|my\s+)?(.+?)[.!]?$", turn["meaning"], re.IGNORECASE)
            if opened:
                return f"close {opened.group(1)}"
    if not use_model or not _FOLLOW_UP.search(request):
        return text
    from agentic_core.processor import _get_routing_llm
    from agentic_core.quick_commands import quick_steps
    from capabilities.personal import skills
    if skills.parse(request) or quick_steps(request):
        return text  # already a complete request, for example "remember that ..."
    history = "\n".join(f"- {turn['meaning']}" for turn in turns)
    prompt = ("Rewrite the user's new message as one complete, standalone request, using their earlier messages only "
              "to fill in what words such as 'it', 'there' or 'what about' refer to. Do not add actions, answer, or "
              "explain. If it already stands on its own, return it unchanged. Output only the request.\n"
              f"Earlier messages, oldest first:\n{history}\nNew message: {request}")
    try:
        answer = str(_get_routing_llm(f"{history}\n{request}", "Follow-up").invoke([("system", prompt)]).content)
    except Exception as exc:
        print(f"[Dialogue] Follow-up left as said: {type(exc).__name__}")
        return text
    answer = answer.strip().strip("\"'").strip()
    if not answer or "\n" in answer or len(answer) > 200:
        return text
    if answer != request:
        print(f"[Dialogue] Understood as: '{answer}'")
    return answer
