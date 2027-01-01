"""Questions asked while the free AI allowance was used up: kept, then answered when it returns."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

MAX_WAITING = 5
EXPIRES = 24 * 3600
MAX_TRIES = 3
_lock = threading.RLock()
# Only questions and research. Something to do now may be wrong to do hours later.
_QUESTION = re.compile(
    r"(?:please\s+)?(?:who|what|when|where|why|which|how|is|are|was|were|does|do|did|can|could|should|would|will|if|explain|compare|describe|summari[sz]e|"
    r"research|find out|tell me|suggest|recommend|give me|help me understand|teach me|list|calculate|solve)\b", re.IGNORECASE)
_NOW_ONLY = re.compile(r"\b(?:screen|clipboard|window|this (?:page|error|app)|right now|currently (?:open|playing)|can you hear)\b", re.IGNORECASE)


def _path() -> str:
    from config.paths import DATA_DIR
    return os.path.join(DATA_DIR, "waiting.json")


def load() -> list[dict]:
    with _lock:
        try:
            with open(_path(), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return []
        return [item for item in data if time.time() - item["at"] < EXPIRES] if isinstance(data, list) else []


def _save(items: list[dict]) -> None:
    temporary = _path() + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(items, handle, ensure_ascii=False)
    os.replace(temporary, _path())


def keep(question: str, minutes: int | None) -> str | None:
    """Keep the question and say so; None when it is not one that can wait."""
    from agentic_core import agent, proactive
    question = question.strip()
    asked = re.sub(r"^(?:(?:please|can you|could you|would you|will you)\s+)+", "", question, flags=re.IGNORECASE)
    if agent._DIRECT.match(asked) or (asked != question and not _QUESTION.match(asked)):
        return None  # something to do, not something to answer
    if not proactive.ENABLED or not _QUESTION.match(question) or _NOW_ONLY.search(question) or len(question) > 1000:
        return None
    with _lock:
        items = load()
        if not any(item["q"].lower() == question.lower() for item in items):
            if len(items) >= MAX_WAITING:
                return None
            _save([*items, {"id": uuid.uuid4().hex[:8], "at": time.time(), "q": question, "tries": 0}])
    when = f"in about {minutes} minute{'s' if minutes != 1 else ''}" if minutes and minutes < 90 else f"in about {round(minutes / 60)} hours" if minutes else "soon"
    return f"My free AI requests are used up for now. I've kept your question and I'll answer it {when}, as long as I'm running."


def _change(ident: str, tries: int | None = None) -> bool:
    """Remove a question, or count a failed try. False when it is already gone."""
    with _lock:
        items = load()
        if not any(item["id"] == ident for item in items):
            return False
        _save([{**item, "tries": tries} if item["id"] == ident else item for item in items if item["id"] != ident or tries is not None])
        return True


def report() -> str:
    items = load()
    if not items:
        return "No questions are waiting."
    from agentic_core.answers import ago
    lines = "\n".join(f"- {item['q'][:140]} ({ago(item['at'])})" for item in items)
    return f"{len(items)} question{'s are' if len(items) != 1 else ' is'} waiting for my AI requests to return.\n---\n{lines}"


def clear() -> str:
    with _lock:
        count = len(load())
        _save([])
    return f"I've dropped {count} waiting question{'s' if count != 1 else ''}." if count else "No questions were waiting."


async def tick() -> dict | None:
    """Answer the oldest waiting question once the model can be asked again."""
    from agentic_core import agent, answers
    items = load()
    if not items or agent.models.wait_minutes() is not None or not agent.models.available():
        return None
    item = items[0]
    print("[Waiting] Answering a kept question")
    result = await agent.work_unattended({"title": "Answer the user's question", "deadline": "now", "asked": item["q"], "steps": []},
                                         {"id": item["id"], "what": item["q"]})
    if not result or result.get("execution") != "Success" or not result.get("response"):
        # Running out of requests again is not the question's fault.
        if agent.models.wait_minutes() is None:
            tries = item["tries"] + 1
            _change(item["id"], tries if tries < MAX_TRIES else None)
            if tries >= MAX_TRIES:
                return {"question": item["q"], "message": "I'm sorry, I couldn't work out the question I kept for you.", "result": None, "private": False}
        return None
    if not _change(item["id"]):
        return None  # the user dropped it meanwhile
    # Background work ends with a note about what was made; for a question, the answer is enough.
    text = re.sub(r"\n\s*-{3,}\s*\n\W*What I (?:made|did)\b.*\Z", "", result["response"], flags=re.IGNORECASE | re.DOTALL)
    result["response"] = re.sub(r"^NEEDS YOU:?\s*", "", text)
    answers.record(item["q"], result)
    return {"question": item["q"], "message": result["response"], "result": result, "private": bool(result["agent"].get("personal"))}
