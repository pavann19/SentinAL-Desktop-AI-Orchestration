"""The agent's earlier answers, kept on this PC so they can be found again and not paid for twice.

Answers that drew on private text (files, screen, calendar, email) are never kept."""
from __future__ import annotations

import json
import os
import re
import threading
import time

KEEP = 300
REUSE_SECONDS = 24 * 3600
LOOKED_UP_SECONDS = 6 * 3600      # an answer built on web pages goes stale sooner
_lock = threading.RLock()
FRESH = re.compile(r"^ask (?:it )?(?:again|afresh)\s*:\s*", re.IGNORECASE)


def _path() -> str:
    from config.paths import DATA_DIR
    return os.path.join(DATA_DIR, "answers.json")


def load() -> list[dict]:
    with _lock:
        try:
            with open(_path(), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return []
        return data if isinstance(data, list) else []


def _save(items: list[dict]) -> None:
    temporary = _path() + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(items, handle, ensure_ascii=False)
    os.replace(temporary, _path())


def _key(question: str) -> str:
    return re.sub(r"[^\w%+*/.-]+", " ", question.lower()).strip(" .")


def record(question: str, output: dict, *, depends: bool = False) -> None:
    """depends: the question only makes sense after what was said before it."""
    work = output.get("agent")
    if not work or work.get("private") or work.get("personal") or work.get("reused") or output.get("execution") != "Success":
        return
    from agentic_core import agent
    from system_services.privacy_router import privacy_guard
    tools = {entry["tool"] for entry in work.get("log", [])}
    text = str(output.get("response", ""))
    if privacy_guard.without_secrets(f"{question}\n{text}") != f"{question}\n{text}":
        return
    changed = bool(tools & agent.ACTIONS)
    reusable = not (depends or changed or agent._CHANGING.search(question) or agent._PERSONAL.search(question) or agent._ONGOING.search(question)
                    or re.search(r"\b(?:today|tonight|tomorrow|yesterday|now|this (?:week|month|year|morning|evening)|random|joke|you|your)\b", question, re.IGNORECASE)
                    or text.rstrip().endswith("?") or tools & {"news", "weather", "time_in", "pc_status", "storage_report"})
    with _lock:
        items = [item for item in load() if _key(item["q"]) != _key(question)]
        _save([*items, {"at": time.time(), "q": question[:400], "a": text[:4000], "web": bool(tools & agent._LOOKED_UP), "reuse": reusable}][-KEEP:])


def reuse(question: str) -> dict | None:
    """An earlier answer to exactly this question, while it is still good."""
    key = _key(question)
    item = next((item for item in reversed(load()) if item.get("reuse") and _key(item["q"]) == key), None)
    if not item or not 0 <= time.time() - item["at"] < (LOOKED_UP_SECONDS if item["web"] else REUSE_SECONDS):
        return None
    return {"input": question, "steps": [], "validation": "Approved", "execution": "Success", "response": item["a"], "failure_category": "success",
            "capability_tier": "T0", "requires_confirmation": False,
            "agent": {"turns": 0, "log": [], "personal": False, "private": False, "reused": ago(item["at"])}}


def ago(moment: float) -> str:
    minutes = round((time.time() - moment) / 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = round(minutes / 60)
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = round(hours / 24)
    return "yesterday" if days == 1 else f"{days} days ago"


def _headline(text: str) -> str:
    from agentic_core.presentation import split
    return split(text)[0]


def find(topic: str) -> str:
    """What was said about a topic: the best match in full, then other matches."""
    from capabilities.personal.profile import _words
    items = load()[::-1]
    if not items:
        return "I haven't kept any answers yet. From now on I'll remember what I tell you, except anything taken from your private files."
    if not topic.strip():
        lines = "\n".join(f"- {item['q'][:70].replace(':', ' ').strip('? ')}: {_headline(item['a'])[:130]} ({ago(item['at'])})" for item in items[:7])
        return f"Here are my last {min(len(items), 7)} answers.\n---\n{lines}" if len(items) > 1 else f"My last answer was {ago(items[0]['at'])}.\n---\n{lines}"
    wanted = _words(topic)
    scored = [(2 * len(wanted & _words(item["q"])) + len(wanted & _words(item["a"])), item) for item in items]
    # sorted() keeps the newest first among equals
    found = [item for score, item in sorted(scored, key=lambda pair: -pair[0]) if score >= max(1, len(wanted))]
    if not wanted or not found:
        return f"I don't have an earlier answer about {topic.strip()}."
    from agentic_core.presentation import split
    said, rest = split(found[0]["a"])
    others = "\n".join(f"- Also {ago(item['at'])}: {item['q'][:110]}" for item in found[1:4])
    body = "\n".join(part for part in (f"- You asked: {found[0]['q'][:160]}", rest, others) if part)
    return f"{ago(found[0]['at']).capitalize()} I told you: {said}\n---\n{body}"


def clear() -> str:
    with _lock:
        count = len(load())
        _save([])
    return f"I've erased {count} saved answer{'s' if count != 1 else ''}."
