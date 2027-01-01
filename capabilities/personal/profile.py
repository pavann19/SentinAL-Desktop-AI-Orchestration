"""What the user has told the assistant about themselves. One local JSON file, nothing else."""
from __future__ import annotations

import json
import os
import re
import threading

from config.paths import DATA_DIR

PATH = os.path.join(DATA_DIR, "profile.json")
MAX_FACTS = 200
_lock = threading.RLock()


def load() -> dict:
    with _lock:
        try:
            with open(PATH, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
    return data if isinstance(data, dict) else {}


def update(**values) -> dict:
    """Set the given keys; None removes one. Written whole, so a crash cannot truncate it."""
    with _lock:
        data = load()
        for key, value in values.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        temporary = PATH + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(temporary, PATH)
        return data


_COMMON = {"the", "a", "an", "my", "me", "i", "is", "are", "was", "what", "who", "when", "where", "which", "do", "does", "did", "you", "know", "about", "remember", "that", "of", "to", "in", "on", "for", "and", "how", "much", "many", "your", "tell"}


def _words(text: str) -> set[str]:
    return {word.rstrip("s") for word in re.findall(r"[a-z0-9]+", text.lower().replace("'s", ""))} - _COMMON


def remember(fact: str) -> str:
    fact = fact.strip().rstrip(".")
    if not fact:
        return "ERROR: I didn't catch what to remember."
    with _lock:
        facts = [item for item in load().get("facts", []) if item.lower() != fact.lower()]
        update(facts=(facts + [fact])[-MAX_FACTS:])
    return f"I'll remember that {_to_second_person(fact)}."


def _to_second_person(text: str) -> str:
    for pattern, word in ((r"\bI am\b|\bI'm\b", "you are"), (r"\bmy\b", "your"), (r"\bmine\b", "yours"),
                          (r"\bme\b", "you"), (r"\bI\b", "you")):
        text = re.sub(pattern, word, text, flags=re.IGNORECASE)
    return text


def matching(query: str, limit: int = 5) -> list[str]:
    """Facts sharing the most words with the question, newest first on a tie."""
    wanted = _words(query)
    scored = [(len(wanted & _words(fact)), index, fact) for index, fact in enumerate(load().get("facts", []))]
    return [fact for score, _, fact in sorted(scored, reverse=True) if score][:limit]


def recall(query: str = "") -> str:
    data = load()
    if query:
        found = matching(query)
        if found:
            return "You told me " + "; and ".join(_to_second_person(fact) for fact in found[:3]) + "."
        return "You haven't told me that yet. Say 'remember that' and I'll keep it."
    parts = []
    if data.get("name"):
        parts.append(f"your name is {data['name']}")
    if data.get("city"):
        parts.append(f"you're in {data['city']}")
    parts += [_to_second_person(fact) for fact in data.get("facts", [])[-10:]]
    return "I know that " + "; ".join(parts) + "." if parts else "You haven't told me anything about yourself yet."


def forget(query: str) -> str:
    with _lock:
        facts = load().get("facts", [])
        found = matching(query, limit=MAX_FACTS)
        if not found:
            return f"ERROR: I have nothing saved about {query}."
        if len(found) > 1:
            exact = [fact for fact in found if query.lower() in fact.lower()]
            if len(exact) != 1:
                return "ERROR: That matches several things: " + "; ".join(found[:4]) + ". Which one exactly?"
            found = exact
        update(facts=[fact for fact in facts if fact != found[0]])
    return f"Forgotten: {_to_second_person(found[0])}."


def address() -> str:
    return load().get("name") or "Boss"
