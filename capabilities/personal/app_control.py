"""Working inside a desktop app: see its controls, use one, and look again.

Controls are read through Windows UI Automation, the interface screen readers use, so nothing
depends on pixel positions. Three things keep it contained:
- The user approves each app first, and that lasts ten minutes.
- Buttons that send, delete, buy, install and so on, and any that cannot be identified, need
  their own approval each time (see `risky`); `act` refuses them without it.
- Terminals, browsers, password managers and system tools are never controlled, and password
  boxes are neither read nor filled in."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

GRANT_SECONDS = 600
MAX_CONTROLS = 80
BLOCKED = {"cmd", "powershell", "powershell_ise", "pwsh", "windowsterminal", "openconsole", "wt", "conhost", "bash", "wsl", "mintty", "putty",
           "regedit", "mmc", "taskmgr", "msconfig", "gpedit", "securityhealthui", "credentialuibroker", "consent", "control", "msiexec",
           "chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "iexplore", "arc",
           "keepass", "keepassxc", "1password", "bitwarden", "lastpass", "dashlane", "code", "pycharm64", "idea64", "devenv"}
CHAT = {"discord", "slack", "ms-teams", "msteams", "teams", "whatsapp", "whatsapp.root", "telegram", "signal", "outlook", "olk", "hxoutlook", "zoom"}
_RISKY = re.compile(
    r"\b(?:send|submit|post|publish|share|reply|forward|call|delete|remove|erase|discard|don'?t save|do ?n.t save|clear all|empty|reset|format|"
    r"buy|pay|order|purchase|checkout|check out|subscribe|transfer|confirm|accept|agree|allow|yes|sign (?:in|out)|log ?(?:in|out)|"
    r"uninstall|install|update|run|execute|replace|overwrite|shut ?down|restart|print)\b", re.IGNORECASE)
_KEYS = {"enter": "{ENTER}", "tab": "{TAB}", "escape": "{ESC}", "backspace": "{BACKSPACE}", "up": "{UP}", "down": "{DOWN}",
         "left": "{LEFT}", "right": "{RIGHT}", "home": "{HOME}", "end": "{END}", "page up": "{PGUP}", "page down": "{PGDN}",
         **{f"ctrl+{letter}": f"^{letter}" for letter in "abfinostuyz"}, "ctrl+end": "^{END}", "ctrl+home": "^{HOME}"}
_USABLE = {"Button", "CheckBox", "ComboBox", "Document", "Edit", "Hyperlink", "ListItem", "MenuItem", "RadioButton", "Slider",
           "SplitButton", "TabItem", "TreeItem", "DataItem", "Spinner"}
_FRAME = re.compile(r"^(?:minimi[sz]e|maximi[sz]e|restore|close|system)\b", re.IGNORECASE)

# A window showing one of these is not read at all: removing secrets line by line could miss one.
_SECRET_FILE = re.compile(r"(?:^|[\\/\s*])\.env\b|passwords?|passwd|credentials?|secrets?|recovery (?:code|key)|seed phrase|id_rsa|\.(?:pem|key|kdbx|pfx)\b", re.IGNORECASE)

_granted: dict[int, float] = {}    # window handle -> when the approval ends
_controls: dict[str, tuple] = {}   # id -> (window handle, process name, control, kind, name)
_typed: dict[int, str] = {}        # window handle -> text this assistant put there
_shown: dict[int, dict[str, str]] = {}  # window handle -> what the last look listed
_next = 0
# UI Automation objects belong to the thread that made them, so one thread does all the work.
_thread = ThreadPoolExecutor(1, thread_name_prefix="app-control")


def _on_thread(work, *arguments, seconds: float = 30):
    try:
        return _thread.submit(work, *arguments).result(timeout=seconds)
    except FutureTimeout:
        return "ERROR: that app didn't respond in time."
    except Exception as exc:
        return f"ERROR: that app couldn't be used: {type(exc).__name__}."


def _program(process: str) -> str:
    return process.lower().removesuffix(".exe")


def _find(app: str) -> tuple[int, str, str] | None:
    from agentic_core.quick_commands import CLOSABLE_APPS
    from capabilities.personal.awareness import user_windows
    wanted = app.lower().strip()
    if not wanted:
        return None
    windows, image = user_windows(), CLOSABLE_APPS.get(wanted, wanted + ".exe")
    return (next((window for window in windows if window[2] == image), None)
            or next((window for window in windows if wanted in window[1].lower()), None))


def check(app: str) -> str | None:
    """Why this app cannot be used, or None. Called before the user is asked."""
    window = _find(app)
    if not window:
        return f"ERROR: there is no open window for {app}. Open it with 'do' first."
    # Store apps all run under one host program, so those are recognised by their title.
    system = _program(window[2]) == "applicationframehost" and window[1].strip().lower() in {"settings", "windows security", "microsoft store"}
    if system or _program(window[2]) in BLOCKED:
        return f"ERROR: for safety I don't control {window[1][:40] if system else _program(window[2])} windows. Do it another way or tell the user."
    return None


def _value(control) -> str:
    try:
        if control.element_info.element.CurrentIsPassword:
            return "(password box: never read or fill this in)"
    except Exception:
        pass
    kind = control.element_info.control_type
    try:
        if kind in {"CheckBox"}:
            return "ticked" if control.get_toggle_state() else "not ticked"
        if kind in {"Edit", "Document", "ComboBox", "Spinner"}:
            return _content(control)[:160]
        if kind in {"RadioButton", "TabItem", "ListItem"} and control.is_selected():
            return "selected"
    except Exception:
        pass
    return ""


def _content(control) -> str:
    try:
        return control.iface_value.CurrentValue or ""
    except Exception:
        try:
            return control.iface_text.DocumentRange.GetText(5000) or ""
        except Exception:
            return control.window_text() if control.element_info.control_type == "Document" else ""


def _look(handle: int, process: str, changes_only: bool = False) -> str:
    """The window's text and controls. changes_only leaves out what the last look already showed,
    because every line costs part of the model's small per-minute limit."""
    global _next
    import win32gui
    from pywinauto import Desktop
    if _SECRET_FILE.search(win32gui.GetWindowText(handle)):
        for old in [key for key, item in _controls.items() if item[0] == handle]:
            del _controls[old]
        return "This window is showing a file that holds secrets, so I am not reading it. Ask the user to switch to another file."
    # A control keeps its id between looks, so several can be used in a row.
    known = {tuple(item[2].element_info.runtime_id): key for key, item in _controls.items() if item[0] == handle}
    for old in known.values():
        del _controls[old]
    usable, texts = [], []
    # A dialog, such as "Save changes?", is a window of its own above the approved one.
    for owner in [handle, *_dialogs(handle)]:
        window = Desktop(backend="uia").window(handle=owner).wrapper_object()
        for control in window.descendants():
            information = control.element_info
            name, kind = re.sub(r"\s+", " ", information.name or "").strip(), information.control_type
            try:
                if not information.enabled or not information.visible or _FRAME.match(name):
                    continue
            except Exception:
                continue
            if _SECRET_FILE.search(name):
                continue  # such as another tab that would open a secret file
            if kind == "Text" and name and name not in texts:
                texts.append(name[:120])
            elif kind in _USABLE and (name or kind in {"Edit", "Document", "ComboBox"}):
                usable.append((control, kind, name))
    lines: dict[str, list[str]] = {}
    before, now = _shown.get(handle, {}), {}
    for control, kind, name in usable[:MAX_CONTROLS]:
        key = known.get(tuple(control.element_info.runtime_id))
        if not key or key in _controls:
            _next += 1
            key = f"C{_next}"
        _controls[key] = (handle, process, control, kind, name)
        value = _value(control)
        now[key] = f"{key} {name[:50] or '(unnamed)'}" + (f" = '{value}'" if value else "")
        if not changes_only or before.get(key) != now[key]:
            lines.setdefault(kind, []).append(now[key])
    _shown[handle] = now
    more = f"\n({len(usable) - MAX_CONTROLS} more controls are not shown.)" if len(usable) > MAX_CONTROLS else ""
    shown = " / ".join(texts)[:450]
    return (f"Window: {win32gui.GetWindowText(handle)[:100]}\n" + (f"Text: {shown}\n" if shown else "") + "\n".join(f"{kind}: {'; '.join(items)}" for kind, items in lines.items()) + more
            + ("\n(Controls not listed are unchanged.)" if changes_only else ""))


def _dialogs(handle: int) -> list[int]:
    import win32gui
    found: list[int] = []

    def visit(other, _):
        if win32gui.IsWindowVisible(other) and win32gui.GetWindow(other, 4) == handle and win32gui.GetWindowText(other):  # 4: its owner
            found.append(other)
    win32gui.EnumWindows(visit, None)
    return found


def use(app: str) -> str:
    """Start working in an app the user has just approved."""
    problem = check(app)
    if problem:
        return problem
    handle, _, process = _find(app)
    from capabilities.personal.awareness import bring_forward
    bring_forward(handle)
    _granted[handle] = time.monotonic() + GRANT_SECONDS
    return _on_thread(_look, handle, _program(process))


def approved(app: str) -> tuple[int, str] | None:
    """The window and program of an app the user has already allowed and that is still open."""
    window = _find(app)
    return (window[0], _program(window[2])) if window and _granted.get(window[0], 0) > time.monotonic() else None


def look(app: str) -> str:
    found = approved(app)
    return _on_thread(_look, *found) if found else "ERROR: the user's approval for that app has ended. Call use_app again."


def _keys(key: str) -> list[str]:
    return [part.strip().upper() for part in key.split(",") if part.strip()]


def _allowed(key: str) -> tuple | str:
    found = _controls.get(key.strip().upper())
    if not found:
        return "ERROR: that control id is out of date. Use one from the newest list."
    if _granted.get(found[0], 0) < time.monotonic():
        return "ERROR: the user's approval for that app has ended. Call use_app again."
    return found


def risky(key: str, how: str, text: str) -> bool:
    """Whether this needs the user's approval of its own."""
    keys = _keys(key)
    if len(keys) > 1:
        return any(risky(one, how, text) for one in keys)
    found = _controls.get(key.strip().upper())
    if not found:
        return False  # refused by act
    handle, process, control, kind, name = found
    how, text = how.lower().strip(), text or ""
    if how == "press":
        return text.lower().strip() == "enter" and (process in CHAT or kind not in {"Edit", "Document"})
    if how == "type" and process in CHAT and "\n" in text:
        return True
    if how == "type" and kind != "Document":
        return False
    # Editors reopen the user's own files, so writing where text already stands is confirmed first.
    if how in {"type", "replace"}:
        existing = _on_thread(_content, control, seconds=10)
        return bool(existing.strip()) and existing.strip() != _typed.get(handle, "").strip()
    return not name or _RISKY.search(name) is not None


def describe(key: str, how: str, text: str) -> str:
    keys = _keys(key)
    if len(keys) > 1:
        return ", then ".join(describe(one, how, text) for one in keys)
    found = _controls.get(key.strip().upper())
    where = f"'{found[4] or 'an unnamed ' + found[3].lower()}' in {found[1]}" if found else "an unknown control"
    return {"press": f"press {text} on {where}", "type": f"type into {where}: {text[:200]}",
            "replace": f"replace all the text of {where} with: {text[:200]}"}.get(how.lower().strip(), f"click {where}")


def act(key: str, how: str, text: str = "", approved: bool = False) -> str:
    """Use one control, or click several in order, then report what the window looks like now."""
    keys = _keys(key)
    if len(keys) > 1:
        if how.lower().strip() != "click" or len(keys) > 25:
            return "ERROR: several controls at once can only be clicked, and at most 25."
        for index, one in enumerate(keys):
            result = act(one, "click", "", approved)
            if result.startswith("ERROR"):
                return result + (f" The first {index} clicks were made." if index else "")
        return result
    found = _allowed(key)
    if isinstance(found, str):
        return found
    if not approved and risky(key, how, text):
        return "ERROR: that needs the user's approval."
    return _on_thread(_act, *found[:3], how.lower().strip(), text or "")


def _act(handle: int, process: str, control, how: str, text: str) -> str:
    from capabilities.personal.awareness import bring_forward
    if "password box" in _value(control):
        return "ERROR: password boxes are left to the user."
    if how == "click":
        _click(handle, control)
    elif how in {"type", "replace"}:
        if not text:
            return "ERROR: say what to type."
        problem = _write(handle, control, text, how == "replace")
        if problem:
            return problem
        _typed[handle] = _content(control)
    elif how == "press":
        keys = _KEYS.get({"esc": "escape", "return": "enter"}.get(text.lower().strip(), text.lower().strip()))
        if not keys:
            return f"ERROR: that key isn't available. Use one of: {', '.join(_KEYS)}."
        if not bring_forward(handle):
            return "ERROR: Windows wouldn't bring that app to the front, so the key was not pressed."
        control.set_focus()
        control.type_keys(keys, set_foreground=False)
    else:
        return "ERROR: how must be click, type, replace or press."
    time.sleep(0.5)
    import win32gui
    if not win32gui.IsWindow(handle):
        return "Done. That window has closed."
    return "Done. The window now shows:\n" + _look(handle, process, changes_only=True)


def _click(handle: int, control) -> None:
    """Use the control's own action where it has one: it works even behind another window."""
    for name in ("invoke", "toggle", "select", "expand"):
        method = getattr(control, name, None)
        if method:
            try:
                method()
                return
            except Exception:
                continue
    from capabilities.personal.awareness import bring_forward
    if not bring_forward(handle):
        raise RuntimeError("not in front")
    control.click_input()


def _write(handle: int, control, text: str, replace: bool) -> str | None:
    """Put text in a box and check that it arrived. Without `replace`, existing text is kept."""
    before = _content(control)
    wanted = text if replace or not before else before.rstrip("\r\n") + ("\n" if control.element_info.control_type == "Document" else "") + text
    try:
        control.iface_value.SetValue(wanted)
    except Exception:
        from capabilities.personal.awareness import bring_forward
        if not bring_forward(handle):
            return "ERROR: Windows wouldn't bring that app to the front, so nothing was typed."
        import pyperclip
        copied = pyperclip.paste()
        try:
            control.set_focus()
            control.type_keys("^a" if replace else "^{END}", set_foreground=False)
            pyperclip.copy(text if replace or not before else wanted[len(before.rstrip(chr(13) + chr(10))):])
            control.type_keys("^v", set_foreground=False)
            time.sleep(0.4)
        finally:
            pyperclip.copy(copied)
    plain = lambda value: re.sub(r"\s+", "", value)
    after = _content(control)
    if after and plain(text)[:200] not in plain(after):
        return "ERROR: the text did not arrive in that box. Look again and try another way."
    return None
