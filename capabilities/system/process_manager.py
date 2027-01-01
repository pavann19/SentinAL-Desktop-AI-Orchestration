# capabilities/system/process_manager.py
# Process Management capability for SentinAL.
# Provides safe tasklist inspection and targeted taskkill for user-owned processes.
#
# Design:
#   - tasklist() wraps `tasklist /fo csv /nh` and parses output
#   - kill_process() ONLY kills non-system processes (validates against SOFT_SENSITIVE_TARGETS)
#   - All results returned as structured dicts for LLM summarization

import logging
import os
import re
import subprocess
import time

from config.constants import SENSITIVE_TARGETS, SOFT_SENSITIVE_TARGETS

_logger = logging.getLogger("ProcessManager")

# Processes that must never be killed — OS integrity protection
_PROTECTED_PROCESS_PREFIXES = {
    "system", "smss", "csrss", "wininit", "winlogon", "services",
    "lsass", "lsm", "svchost", "dwm", "conhost", "explorer",
    "spoolsv", "audiodg", "taskhost", "taskhostw", "sihost",
    "fontdrvhost", "runtimebroker", "securityhealthservice",
}


class ProcessSnapshot(list):
    """A list-compatible result that distinguishes no matches from unavailable evidence."""
    def __init__(self, values=(), *, available=True):
        super().__init__(values)
        self.available = available


def _running() -> list[tuple[str, int]]:
    """(image name, pid) of every process, from one operating-system snapshot."""
    if os.name != "nt":
        import psutil
        return [(process.info["name"], process.info["pid"]) for process in psutil.process_iter(["name", "pid"])]
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("name", wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # 2: processes
    if snapshot in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry, found = Entry(), []
        entry.size = ctypes.sizeof(Entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found.append((entry.name, entry.pid))
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # 18: no more entries, the normal end
            raise ctypes.WinError(ctypes.get_last_error())
        return found
    finally:
        kernel.CloseHandle(snapshot)


def _memory_kb(pid: int) -> str:
    import psutil
    try:
        return f"{psutil.Process(pid).memory_info().rss // 1024:,} K"
    except psutil.Error:
        return "N/A"


def list_processes(name_filter: str = "", with_memory: bool = False) -> list[dict]:
    """
    Returns a list of running processes as structured dicts.
    Optionally filtered by a case-insensitive name substring.

    This runs before and after every command, so it reads the process table directly:
    tasklist.exe took about a second each time.

    Returns:
        [{"name": str, "pid": int, "mem_kb": str}]   (mem_kb is "" unless with_memory)
    """
    try:
        running = _running()
        processes = [{"name": name, "pid": pid, "mem_kb": _memory_kb(pid) if with_memory else ""}
                     for name, pid in running if name and name_filter.lower() in name.lower()]
        _logger.info(f"list_processes: found {len(processes)} matching '{name_filter}'")
        return ProcessSnapshot(processes, available=bool(running) and all(name for name, _ in running))

    except Exception as e:
        _logger.error(f"list_processes error: {e}")
        return ProcessSnapshot(available=False)


def _app_windows(image: str) -> list[int]:
    """Visible top-level windows of one app, including Store apps shown by a host process."""
    import psutil
    import win32gui
    import win32process

    title = {"calculatorapp.exe": "Calculator"}.get(image)
    found = []

    def visit(handle, _):
        if not win32gui.IsWindowVisible(handle) or not win32gui.GetWindowText(handle):
            return
        try:
            name = psutil.Process(win32process.GetWindowThreadProcessId(handle)[1]).name().lower()
        except psutil.Error:
            return
        if name == image or (title and name == "applicationframehost.exe"
                             and win32gui.GetWindowText(handle) == title):
            found.append(handle)

    win32gui.EnumWindows(visit, None)
    return found


def close_app(target: str, timeout: float = 4.0) -> str:
    """Ask an app's windows to close, as the X button does, then check that they did.

    The app may still ask about unsaved work; it is never forced to exit."""
    from agentic_core.quick_commands import CLOSABLE_APPS

    image = (target or "").strip().lower()
    if image not in CLOSABLE_APPS.values():
        return f"ERROR: I can only close everyday apps by name, not '{target}'."
    name = next(spoken for spoken, value in CLOSABLE_APPS.items() if value == image)
    try:
        import win32con
        import win32gui
        windows = _app_windows(image)
        if not windows:
            return f"ERROR: {name} has no open window to close."
        for handle in windows:
            win32gui.PostMessage(handle, win32con.WM_CLOSE, 0, 0)
        deadline = time.monotonic() + timeout
        while _app_windows(image):
            if time.monotonic() > deadline:
                return f"ERROR: {name} is still open. It may be asking about unsaved work."
            time.sleep(0.2)
        return f"I have closed {name}."
    except Exception as e:
        _logger.error(f"close_app error: {e}")
        return f"ERROR closing {name}: {e}"


def kill_process(target: str) -> str:
    """
    Terminates a process by name or PID. Enforces a strict allow-list
    to prevent killing system-critical processes.

    Args:
        target: Process name (e.g. 'notepad.exe') or PID string (e.g. '1234')

    Returns:
        str: Human-readable result message
    """
    if not target:
        return "ERROR: No process name or PID specified."

    target_lower = target.lower().strip()

    # 1. Block any protected OS processes
    base_name = re.sub(r'\.exe$', '', target_lower)
    if base_name in _PROTECTED_PROCESS_PREFIXES:
        _logger.warning(f"kill_process BLOCKED — protected process: {target}")
        return f"I can't terminate '{target}' — it's a protected OS process."

    # 2. Block SENSITIVE_TARGETS and SOFT_SENSITIVE_TARGETS keywords
    for blocked in SENSITIVE_TARGETS + SOFT_SENSITIVE_TARGETS:
        if blocked.strip().lower() in target_lower:
            _logger.warning(f"kill_process BLOCKED — policy match '{blocked}': {target}")
            return f"I can't terminate '{target}' — it matches a protected policy keyword."

    # 3. Determine if target is a PID or name
    is_pid = target.strip().isdigit()
    filter_flag = "/PID" if is_pid else "/IM"

    try:
        result = subprocess.run(
            ["taskkill", filter_flag, target.strip(), "/F"],
            capture_output=True, text=True, timeout=10,
            check=False,  # returncode checked explicitly below, not via exception
        )
        if result.returncode == 0:
            msg = f"Process '{target}' terminated successfully."
            _logger.info(msg)
            return msg
        else:
            err = result.stderr.strip() or result.stdout.strip()
            _logger.warning(f"taskkill failed for '{target}': {err}")
            return f"Could not terminate '{target}': {err}"

    except subprocess.TimeoutExpired:
        return f"ERROR: taskkill timed out for '{target}'."
    except Exception as e:
        _logger.error(f"kill_process error: {e}")
        return f"ERROR terminating '{target}': {e}"
