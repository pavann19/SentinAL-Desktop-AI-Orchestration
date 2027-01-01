"""Everyday requests with one clear meaning, resolved without a model.

Each parser returns None unless the whole request matches, so anything unusual still
goes through the normal router. Nothing here runs an action: the steps returned are
validated, tiered and approved like any other.
"""
from __future__ import annotations

import ast
import operator
import os
import re

from config.paths import known_folder

_POLITE = r"(?:(?:please|can you|could you|would you)\s+)?"

# Spoken name -> process image. Closing asks the window to close; it is never a kill.
CLOSABLE_APPS = {
    "notepad": "notepad.exe", "calculator": "calculatorapp.exe", "calc": "calculatorapp.exe",
    "paint": "mspaint.exe", "chrome": "chrome.exe", "google chrome": "chrome.exe",
    "edge": "msedge.exe", "microsoft edge": "msedge.exe", "firefox": "firefox.exe",
    "brave": "brave.exe", "word": "winword.exe", "excel": "excel.exe",
    "powerpoint": "powerpnt.exe", "outlook": "outlook.exe", "teams": "ms-teams.exe",
    "vs code": "code.exe", "vscode": "code.exe", "visual studio code": "code.exe",
    "spotify": "spotify.exe", "discord": "discord.exe",
}


def close_app_step(text: str) -> dict | None:
    match = re.fullmatch(
        _POLITE + r"(?:close|quit|exit)\s+(?:the\s+|my\s+)?(.+?)"
        r"(?:\s+(?:app|application|program|window))?(?:\s+(?:please|now|for me))?[.!]?",
        text.strip(), re.IGNORECASE)
    name = match.group(1).lower() if match else ""
    image = CLOSABLE_APPS.get(name)
    if not image:
        return None
    return {"intent": "ProcessManagementIntent", "action": "close", "target": image,
            "speech_response": f"Closing {name}."}


_NUMBER = r"-?\d+(?:\.\d+)?"
_WORD_OPERATORS = (
    (r"\bmultiplied by\b|\btimes\b|(?<=\d)\s*[x×]\s*(?=[\d(-])", "*"),
    (r"\bdivided by\b|\bover\b|÷", "/"),
    (r"\bplus\b", "+"), (r"\bminus\b", "-"),
)
_OPERATIONS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _evaluate(node):
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_evaluate(node.operand)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATIONS:
        return _OPERATIONS[type(node.op)](_evaluate(node.left), _evaluate(node.right))
    raise ValueError("not arithmetic")


def arithmetic_answer(text: str) -> str | None:
    """Exact answer for plain arithmetic; only numbers and + - * / ( ) are evaluated."""
    if len(text) > 120:
        return None
    body = re.sub(r"^(?:please\s+)?(?:what(?:['’]s| is)|whats|calculate|compute|how much is)\s+", "",
                  text.strip().lower())
    added = re.fullmatch(r"(?:the )?sum of (.+?)[?=. ]*", body)
    if added:
        body = re.sub(r"\band\b|,", "+", added.group(1))
    body = re.sub(r"(?<=\d),(?=\d{3}\b)", "", body).rstrip("?=. ")
    percent = re.fullmatch(rf"({_NUMBER})\s*(?:%|percent)\s+of\s+({_NUMBER})", body)
    if percent:
        body = f"{percent.group(1)} * {percent.group(2)} / 100"
    for pattern, symbol in _WORD_OPERATORS:
        body = re.sub(pattern, f" {symbol} ", body)
    if not re.fullmatch(r"[\d\s.+*/()-]+", body) or not re.search(r"\d\s*[+*/-]\s*[-(]*\s*\d", body):
        return None
    # "2026-12-31" and "555-1234" are dates and phone numbers, not subtraction.
    if re.fullmatch(r"\d+(?:-\d+)+", body) and body == text.strip().rstrip("?=. "):
        return None
    try:
        value = _evaluate(ast.parse(body.strip(), mode="eval"))
    except ZeroDivisionError:
        return "That divides by zero, so it has no answer."
    except (SyntaxError, ValueError, OverflowError, RecursionError):
        return None
    if isinstance(value, float):
        value = int(value) if value.is_integer() and abs(value) < 1e15 else round(value, 6)
    return f"The answer is {value:,}."


def create_item_step(text: str) -> dict | None:
    """One new folder or empty file. Existing items are never overwritten."""
    match = re.fullmatch(
        _POLITE + r"(?:create|make)\s+(?:(?:a|an)\s+)?(?:new\s+)?(?:empty\s+)?"
        r"(?P<kind>folder|directory|(?:text\s+)?file)\s+(?:called|named)\s+"
        r"[\"']?(?P<name>[^\\/:*?\"<>|%&;^$`!\r\n]+?)[\"']?"
        r"(?:\s+(?:in|on|inside|at)\s+(?:(?:the|my)\s+)?"
        r"(?:(?P<place>desktop|documents?|downloads?|pictures|music|videos)(?:\s+folder)?"
        r"|[\"']?(?P<path>[a-z]:[\\/][^:*?\"<>|%&;^$`!\r\n]*?)[\"']?))?[.!]?",
        text.strip(), re.IGNORECASE)
    if not match:
        return None
    name = match.group("name").strip().rstrip(".")
    # A name that still holds a location or a second clause was not understood.
    if not name or re.search(r"\s(?:in|on|inside|at|and|then|with|containing)\s", f" {name} ", re.IGNORECASE):
        return None
    base = match.group("path") or known_folder(match.group("place") or "desktop")
    if not base:
        return None
    is_file = "file" in match.group("kind").lower()
    if is_file and "text" in match.group("kind").lower() and "." not in name:
        name += ".txt"
    path = os.path.normpath(os.path.join(base, name))
    command = f'fsutil file createnew "{path}" 0' if is_file else f'mkdir "{path}"'
    return {"intent": "GeneralizedOSIntent", "target": "", "prompt": text,
            "actions": [{"type": "shell", "payload": command}],
            "speech_response": f"Created {name}."}


_VOLUME = re.compile(
    _POLITE + r"(?:(?:un)?mute(?:\s+(?:the\s+)?(?:volume|sound|audio|speakers?))?"
    r"|(?:set|turn|change|put)\s+(?:the\s+|my\s+)?volume\s+(?:to|at|up to|down to)\s+[\w ]+?(?:\s*%|\s+percent)?"
    r"|(?:turn|crank)\s+(?:the\s+|my\s+)?volume\s+(?:up|down)|turn\s+(?:up|down)\s+(?:the\s+|my\s+)?volume"
    r"|(?:raise|lower|increase|decrease|reduce)\s+(?:the\s+|my\s+)?volume|volume\s+(?:up|down|\d{1,3}\s*%?))"
    r"(?:\s+please)?[.!]?", re.IGNORECASE)


def device_step(text: str) -> dict | None:
    """Volume and window requests whose handler also needs no model."""
    from capabilities.system.window_manager import _keyword_action

    if _VOLUME.fullmatch(text.strip()):
        return {"intent": "MediaControlIntent", "target": "", "prompt": text, "speech_response": "Done."}
    if _keyword_action(text):
        return {"intent": "WindowManagementIntent", "target": "", "prompt": text, "speech_response": "Done."}
    return None


_REMINDER = re.compile(
    _POLITE + r"(?:remind me\b.+|(?:set|start|create|add)\s+(?:a|an|another)\s+(?:[\w-]+\s+){0,3}(?:timer|reminder|alarm)\b.*"
    r"|wake me(?: up)?\b.+)", re.IGNORECASE)


def quick_steps(text: str) -> list[dict] | None:
    from agentic_core import instant
    answer = arithmetic_answer(text) or instant.answer(text)
    if answer:
        return [{"intent": "ConversationalIntent", "message": answer, "speech_response": answer}]
    if re.fullmatch(_POLITE + r"(?:show|list|what are|read)(?: me)? (?:all )?(?:my |the )?(?:pending |saved )?(?:reminders|tasks|timers)[?.!]?", text.strip(), re.IGNORECASE):
        return [{"intent": "SchedulerIntent", "action": "list", "target": "", "prompt": "list my reminders", "speech_response": "Here they are."}]
    if _REMINDER.fullmatch(text.strip()):
        return [{"intent": "SchedulerIntent", "target": "", "prompt": text, "speech_response": "Saved."}]
    step = close_app_step(text) or create_item_step(text) or device_step(text)
    return [step] if step else None
