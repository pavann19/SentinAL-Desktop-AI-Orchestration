"""Turns an answer into one short sentence to say and a card to look at.

Hearing a long passage is slow and leaves nothing to act on. So only the conclusion is spoken,
and everything else goes on a card of points, tables or steps with buttons. The full text is
kept, so "read it all" and "save that" work afterwards, without another model request."""
from __future__ import annotations

import json
import re
import threading

SPOKEN_CHARS = 200
_last: dict = {"title": "", "text": ""}
_lock = threading.Lock()


def last() -> dict:
    with _lock:
        return dict(_last)


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"\s+", " ", re.sub(r"\*\*|__|`|<br\s*/?>", " ", text)).strip()


def _sentences(text: str) -> list[str]:
    # Not after an initial, a number's point or a short title, such as "Dr. Rao" or "9 a.m. on".
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z\"'“(₹\d])", text.strip())
    joined: list[str] = []
    for part in parts:
        if joined and re.search(r"(?:\b(?:Dr|Mr|Mrs|Ms|Prof|St|vs|No|e\.g|i\.e)|\b[A-Z])\.$", joined[-1]):
            joined[-1] += " " + part
        else:
            joined.append(part)
    return [part.strip() for part in joined if part.strip()]


def _point(text: str) -> dict:
    """"Label: detail" shown as a label with its detail; anything else is just text."""
    text = _plain(text)
    match = re.match(r"([^:.!?]{2,44}):\s+(\S.*)", text)
    return {"label": match[1], "text": match[2]} if match else {"label": "", "text": text}


def blocks(text: str) -> list[dict]:
    """Points, numbered steps, tables and headings from light markdown."""
    found: list[dict] = []

    def add(kind: str, item) -> None:
        if not found or found[-1]["kind"] != kind:
            found.append({"kind": kind, "items": []})
        found[-1]["items"].append(item)

    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line or re.fullmatch(r"[-*_]{3,}", line):
            continue
        if line.startswith("|") and line.count("|") > 2:
            cells = [_plain(cell) for cell in line.strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", cell or "-") for cell in cells):
                add("table", cells)
            continue
        heading = re.match(r"#{1,6}\s+(.+)", line)
        numbered = re.match(r"\d{1,2}[.)]\s+(.+)", line)
        if heading:
            found.append({"kind": "heading", "items": [_plain(heading[1]).rstrip(":")]})
        elif numbered:
            add("numbers", _point(numbered[1]))
        else:
            add("points", _point(re.sub(r"^(?:[-*•>]\s*)+", "", line)))
    return found


def split(text: str) -> tuple[str, str]:
    """(what to say, the rest). The agent writes both, with a line of --- between them."""
    text = text.strip()
    parts = re.split(r"\n\s*-{3,}\s*\n", text, maxsplit=1)
    said, rest = parts[0].strip(), parts[1].strip() if len(parts) > 1 else ""
    if "\n" in said:
        # Only the first line can be the sentence to say; the others belong on the card.
        first, _, more = said.partition("\n")
        if re.match(r"\s*(?:[-*•|#]|\d{1,2}[.)])", first):
            return "Here is what I have.", "\n".join(part for part in (said, rest) if part)
        said, rest = first.strip(), "\n".join(part for part in (more.strip(), rest) if part)
    if len(said) <= SPOKEN_CHARS:
        return _plain(said), rest
    # A list read aloud, such as "You have 6 events today: ...; ...; ...": say only how it begins.
    opening, colon, items = said.partition(": ")
    if colon and len(opening) <= 90 and items.count("; ") >= 2:
        return _plain(opening) + ".", "\n".join(f"- {item.strip().rstrip('.')}" for item in items.split("; ")) + (f"\n{rest}" if rest else "")
    sentences = _sentences(said)
    spoken = sentences[0]
    while len(sentences) > 1 and len(spoken) < 60 and len(spoken) + len(sentences[1]) < SPOKEN_CHARS:
        sentences[0:2] = [f"{sentences[0]} {sentences[1]}"]
        spoken = sentences[0]
    if len(spoken) > SPOKEN_CHARS + 60:
        cut = max(spoken.rfind(mark, 60, SPOKEN_CHARS) for mark in (", ", "; ", " – ", " — "))
        if cut > 0:
            sentences[0:1] = [spoken[:cut], spoken[cut:].lstrip(",;–— ")]
            spoken = sentences[0] + "."
            sentences[1] = sentences[1][:1].upper() + sentences[1][1:]
    more = "\n".join(f"- {sentence}" for sentence in sentences[1:])
    return _plain(spoken), "\n".join(part for part in (more, rest) if part)


def _shows_goals(result: dict) -> bool:
    actions = {step.get("action") for step in result.get("steps") or [] if isinstance(step, dict)}
    used = {entry["tool"] for entry in (result.get("agent") or {}).get("log", []) if entry["ok"]}
    return bool((actions | used) & {"goals", "goal_done", "start_goal", "revise_goal", "finish_goal_step"})


def build(result: dict | str, request: str = "") -> tuple[str, dict | None]:
    """(what to say, the card to show or None when the sentence says it all)."""
    result = {"response": result} if isinstance(result, str) else result
    text = re.sub(r"^ERROR:\s*", "", str(result.get("response") or result.get("final_response") or "").strip())
    action = next((step.get("action") for step in result.get("steps") or [] if isinstance(step, dict)), "")
    if action == "read_aloud":
        return text, None  # the user asked for all of it
    said, rest = split(text)
    from agentic_core.answers import FRESH
    request = FRESH.sub("", request)
    title = re.sub(r"\s+", " ", request).strip()[:120]
    shown = blocks(rest)
    actions = []
    if _shows_goals(result):
        from agentic_core import goals
        shown = goals.card_blocks() or shown
        actions = goals.card_actions()
        said = said if len(said) <= SPOKEN_CHARS else "Here are your goals."
    if action not in {"save_answer"}:
        with _lock:
            _last.update(title=title or "Answer", text=text)
    if not shown and len(said) < 90 and not result.get("agent") and not actions:
        return said, None
    reused = (result.get("agent") or {}).get("reused")
    if reused:
        actions.append({"label": "Ask afresh", "say": f"ask again: {request}"})
    if result.get("waiting"):
        actions.append({"label": "Don't answer it", "say": "drop waiting questions"})
    if rest:
        actions += [{"label": "Read it all", "say": "read it all"}, {"label": "Save as document", "say": "save that as a document"}]
    return said, {"note": f"From my answer {reused}" if reused else "", "title": title, "headline": said, "blocks": shown, "actions": actions, "text": text}


def full_text() -> str:
    """All of the last answer, in a form that sounds right aloud."""
    text = last()["text"]
    if not text:
        return "ERROR: There is no earlier answer to read."
    lines = []
    for block in [{"kind": "points", "items": [{"label": "", "text": split(text)[0]}]}, *blocks(split(text)[1])]:
        for item in block["items"]:
            if isinstance(item, list):
                line = ", ".join(cell for cell in item if cell)
            elif isinstance(item, dict):
                line = f"{item['label']}: {item['text']}" if item["label"] else item["text"]
            else:
                line = item
            lines.append(line if line.endswith((".", "!", "?")) else line + ".")
    return " ".join(lines)


def save() -> str:
    from capabilities.personal.skills import save_document
    answer = last()
    if not answer["text"]:
        return "ERROR: There is no earlier answer to save."
    return save_document(answer["title"][:1].upper() + answer["title"][1:], answer["text"])


def approval(text: str) -> str:
    """The part of an approval request that matters to a person."""
    match = re.fullmatch(r"Confirmation required \(T\d\): (.+?)\. \S+ is T\d.*?Resend the same request with the confirm token to proceed\.", text, re.DOTALL)
    if not match:
        return text
    raw = re.fullmatch(r"[A-Z]\w+Intent Parameters: (\{.*\})", match[1], re.DOTALL)
    if raw:
        try:
            details = json.loads(raw[1])
            action, prompt = str(details.pop("action")).replace("_", " "), details.pop("prompt", "")
        except (ValueError, KeyError, AttributeError):
            return match[1]
        # Everything else it would act on stays visible: nothing is approved unseen.
        lines = [action[:1].upper() + action[1:], *(f"{key.replace('_', ' ')}: {value}" for key, value in details.items() if value not in ("", None))]
        return "\n".join([*lines, f"You said: {prompt}"] if prompt else lines)
    return re.sub(r" \[[A-Z]\w+Intent\](?=; |$)", "", match[1])
