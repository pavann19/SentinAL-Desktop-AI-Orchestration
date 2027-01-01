"""Find and open the user's own documents."""
from __future__ import annotations

import os
import re
import time

from config.paths import known_folder

# Documents and media only: opening one of these does not run a program.
OPENABLE = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".txt", ".md", ".csv", ".rtf", ".odt",
            ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3", ".wav", ".m4a", ".mp4", ".mkv"}
_KINDS = {"pdf": {".pdf"}, "word": {".docx", ".doc"}, "excel": {".xlsx", ".xls"}, "spreadsheet": {".xlsx", ".xls", ".csv"},
          "powerpoint": {".pptx", ".ppt"}, "presentation": {".pptx", ".ppt"}, "slides": {".pptx", ".ppt"},
          "photo": {".png", ".jpg", ".jpeg", ".webp"}, "picture": {".png", ".jpg", ".jpeg", ".webp"},
          "image": {".png", ".jpg", ".jpeg", ".webp"}, "video": {".mp4", ".mkv"}, "song": {".mp3", ".m4a", ".wav"}}
_FILLER = {"the", "a", "an", "my", "file", "files", "document", "documents", "called", "named", "latest", "newest", "recent", "last", "from", "in", "on", "folder", "downloads", "download", "desktop"}
_SKIP = {"node_modules", "venv", ".venv", "site-packages", "__pycache__", "appdata", "$recycle.bin"}
last_found: str | None = None


def _roots() -> list[str]:
    folders = [known_folder(name) for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")]
    folders += [os.path.join(os.path.expanduser("~"), name) for name in ("Desktop", "Documents")]
    return list(dict.fromkeys(os.path.normpath(folder) for folder in folders if folder and os.path.isdir(folder)))


def search(query: str, seconds: float = 6.0) -> list[str]:
    """Best matches first: most query words in the name, then most recently changed."""
    words = [word for word in re.findall(r"[a-z0-9]+", query.lower()) if word not in _FILLER]
    kinds = set().union(*(_KINDS.get(word.rstrip("s"), _KINDS.get(word, set())) for word in words)) if words else set()
    names = [word for word in words if word not in _KINDS and word.rstrip("s") not in _KINDS]
    if not names and not kinds:
        return []
    deadline = time.monotonic() + seconds
    found: dict[str, tuple] = {}
    for root in _roots():
        for folder, children, files in os.walk(root):
            children[:] = [name for name in children if name.lower() not in _SKIP and not name.startswith(".")]
            if time.monotonic() > deadline:
                break
            for name in files:
                stem, extension = os.path.splitext(name.lower())
                if extension not in OPENABLE or (kinds and extension not in kinds):
                    continue
                score = sum(word in stem for word in names)
                if names and score < len(names) / 2:
                    continue
                path = os.path.join(folder, name)
                try:
                    found[os.path.normcase(path)] = (score, os.path.getmtime(path), path)
                except OSError:
                    continue
    return [item[2] for item in sorted(found.values(), reverse=True)]


def _place(path: str) -> str:
    return os.path.basename(os.path.dirname(path)) or os.path.dirname(path)


def find(query: str) -> str:
    global last_found
    matches = search(query)
    if not matches:
        return f"ERROR: I couldn't find a file matching {query} in your personal folders."
    last_found = matches[0]
    text = f"I found {os.path.basename(matches[0])} in {_place(matches[0])}"
    if len(matches) > 1:
        text += f", and {len(matches) - 1} more, such as {os.path.basename(matches[1])}"
    return text + ". Say 'open it' to open the first one."


def open_file(query: str) -> str:
    global last_found
    path = last_found if query == "it" else next(iter(search(query)), None)
    if not path or not os.path.isfile(path):
        return f"ERROR: I couldn't find a file matching {query} in your personal folders."
    if os.path.splitext(path)[1].lower() not in OPENABLE:
        return "ERROR: I only open documents and media this way."
    last_found = path
    os.startfile(path)
    return f"Opening {os.path.basename(path)}."
