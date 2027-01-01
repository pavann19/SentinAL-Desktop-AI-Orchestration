"""Try it somewhere harmless first, then do it for real.

Code, commands and installs run in a disposable Windows Sandbox: a separate Windows with an
ordinary user of the same name, decoy personal files, and copies of only the files the command
names. Fixed rules, never a language model, judge what changed. The same code may then run on
this PC. When the trial fails, looks harmful or cannot be held, nothing runs.

Creating and deleting files needs no code to be trusted, so that is rehearsed in a moment on a
stand-in for the folder, and the real deletion goes to the Recycle Bin.

A trial lowers the risk, it does not remove it: code can behave differently when it notices a
sandbox. The approval and the validator's blocklists therefore still apply as well.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

_GUEST = Path(__file__).with_name("trial_guest")
SANDBOX = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsSandbox.exe")
MIN_FREE_GB = float(os.getenv("SENTINAL_SANDBOX_MIN_FREE_GB", "3.0"))
MEMORY_MB = 3072
START_SECONDS = 150            # for Windows itself to start and be prepared
COPY_LIMIT = 200 * 1024 ** 2   # of the user's files named in a command
CREATED_LIMIT = (60_000, 3 * 1024 ** 3)  # files and bytes
_one_at_a_time = threading.Lock()

# Set by whoever wants to hear "Trying it in the sandbox first".
announce: ContextVar = ContextVar("trial_announce", default=None)
# The event that is set when the user says stop.
stop: ContextVar = ContextVar("trial_stop", default=None)


@dataclass
class Verdict:
    ok: bool
    reason: str = ""            # why not, in words for the user
    report: dict = field(default_factory=dict)

    def refusal(self) -> str:
        return f"I tried it in the sandbox first and stopped there, so nothing on your PC was changed. {self.reason}"


def _say(text: str) -> None:
    print(f"[Trial] {text}")
    tell = announce.get()
    if tell:
        try:
            tell(text)
        except Exception as exc:  # showing progress must never decide the outcome
            print(f"[Trial] Progress not shown: {type(exc).__name__}")


# ── Which commands need the sandbox ──────────────────────────────────────────
# Windows' own programs that only look. Anything not listed is tried first.
_ONLY_LOOKS = {"dir", "ls", "type", "echo", "ver", "vol", "date", "time", "tree", "where", "whoami", "hostname", "systeminfo", "ipconfig",
               "ping", "tracert", "nslookup", "netstat", "tasklist", "findstr", "find", "fc", "path", "getmac", "driverquery", "help", "cd", "chdir"}
_STOPS_OR_OPENS = {"taskkill", "start", "explorer", "explorer.exe", "notepad", "notepad.exe", "code", "code.exe"}  # no files or code; checked elsewhere
_CHANGES_SETTINGS = re.compile(r"^ipconfig\s.*/(?:release|renew|flushdns|registerdns|setclassid)|^(?:date|time)\s+(?!/t\s*$)\S|^tree\b.*>", re.IGNORECASE)


def _program(command: str) -> str:
    match = re.match(r'\s*(?:"([^"]+)"|(\S+))', command)
    return (match[1] or match[2]).lower() if match else ""


def needs_sandbox(command: str) -> bool:
    """False for commands that only look, that open or close an app, or that only make a new item."""
    if creates(command):
        return False
    program = _program(command)
    return program not in _ONLY_LOOKS | _STOPS_OR_OPENS or bool(_CHANGES_SETTINGS.search(command.strip()))


def creates(command: str) -> tuple[str, str] | None:
    """('folder' or 'file', path) when the command makes one new, empty item and does nothing else."""
    match = re.fullmatch(r'\s*(?:(mkdir|md)|fsutil\s+file\s+createnew)\s+(?:"([^"]+)"|([^\s"]+))(\s+\d+)?\s*', command, re.IGNORECASE)
    if not match or bool(match[1]) == bool(match[4]):
        return None
    return "folder" if match[1] else "file", os.path.abspath((match[2] or match[3]).replace("/", "\\"))


# ── Rehearsing file changes on a stand-in ────────────────────────────────────
def scratch() -> Path:
    from config.paths import DATA_DIR
    place = Path(DATA_DIR) / "trials" / f"{int(time.time())}_{secrets.token_hex(4)}"
    if place.parent.is_dir():
        for old in place.parent.iterdir():  # one that Windows was still holding when its trial ended
            if old.name.split("_")[0].isdigit() and time.time() - int(old.name.split("_")[0]) > 3600:
                shutil.rmtree(old, ignore_errors=True)
    place.mkdir(parents=True)
    return Path(os.path.realpath(place))  # the sandbox never starts when given a shortened name such as GANNOJ~1


def _is_junction(path: str) -> bool:
    try:  # os.path.isjunction only exists from Python 3.12
        return os.lstat(path).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


def _is_link(path: str) -> bool:
    return os.path.islink(path) or _is_junction(path)


def _remove(path: str) -> None:
    """Delete one item. A link is removed itself; what it points to is never entered."""
    if _is_junction(path):
        os.rmdir(path)
    elif os.path.isdir(path) and not os.path.islink(path):
        for entry in os.scandir(path):
            _remove(entry.path)
        os.rmdir(path)
    else:
        os.remove(path)


def rehearse_create(kind: str, path: str) -> Verdict:
    """Make the item in an empty stand-in for its folder, with the neighbours' names in place."""
    if os.path.lexists(path):
        return Verdict(False, f"There is already something called {os.path.basename(path)} there, and I never replace it.")
    place = scratch()
    try:
        # Windows shortens long paths differently, so the name alone is tried in the short stand-in.
        item = place / os.path.basename(path)
        if kind == "folder":
            item.mkdir()
        else:
            item.touch(exist_ok=False)
        if [entry.name for entry in place.iterdir()] != [os.path.basename(path)]:
            return Verdict(False, "Windows would give it a different name from the one you asked for.")
        return Verdict(True)
    except OSError as exc:
        return Verdict(False, f"Windows does not accept that name or place: {exc.strerror or exc}.")
    finally:
        shutil.rmtree(place, ignore_errors=True)


def rehearse_delete(path: str, limit: int = 20_000) -> Verdict:
    """Delete a stand-in made of empty files with the same names, and check that nothing else went."""
    if not os.path.lexists(path):
        return Verdict(False, "It is not there.")
    place = scratch()
    report = {"files": 0, "folders": 0, "links": 0, "bytes": 0}
    try:
        yard, outside = place / "here", place / "elsewhere"
        yard.mkdir()
        outside.mkdir()
        (outside / "must stay").touch()

        def copy_names(source: str, to: Path) -> None:
            if sum(report[kind] for kind in ("files", "folders", "links")) >= limit:
                raise OverflowError
            if _is_link(source):
                report["links"] += 1
                subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(to), str(outside)], capture_output=True, check=True)
            elif os.path.isdir(source):
                report["folders"] += 1
                to.mkdir()
                for number, entry in enumerate(os.scandir(source)):
                    copy_names(entry.path, to / f"{number}")
            else:
                report["files"] += 1
                report["bytes"] += os.path.getsize(source)
                to.touch()

        target = yard / "target"
        neighbour = yard / "neighbour"
        neighbour.touch()
        copy_names(path, target)
        _remove(str(target))
        if os.path.lexists(target) or not neighbour.exists() or not (outside / "must stay").exists():
            return Verdict(False, "Deleting it would also remove something else.", report)
        return Verdict(True, report=report)
    except OverflowError:
        return Verdict(False, f"It holds more than {limit:,} items, which is too much to check. Please delete it yourself if you are sure.", report)
    except (OSError, subprocess.SubprocessError) as exc:
        return Verdict(False, f"I could not check what is inside it ({type(exc).__name__}).", report)
    finally:
        shutil.rmtree(place, ignore_errors=True)


def recycle(path: str) -> bool:
    """Move an item to the Recycle Bin. True when Windows kept it there; raises when nothing was deleted."""
    class Operation(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p), ("pTo", ctypes.c_wchar_p),
                    ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int), ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]

    class Bin(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]

    def items() -> int:
        info = Bin(cbSize=ctypes.sizeof(Bin))
        drive = os.path.splitdrive(path)[0] + "\\"
        return info.i64NumItems if ctypes.windll.shell32.SHQueryRecycleBinW(drive, ctypes.byref(info)) == 0 else -1

    path = os.path.abspath(path)
    before = items()
    undo, no_confirmation, silent, no_error_window = 0x40, 0x10, 0x4, 0x400
    operation = Operation(wFunc=3, pFrom=path + "\0", fFlags=undo | no_confirmation | silent | no_error_window)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if code or operation.fAnyOperationsAborted or os.path.lexists(path):
        raise OSError(f"Windows did not delete it (code {code})")
    return before >= 0 and items() > before


# ── Trying code in the sandbox ───────────────────────────────────────────────
def unavailable() -> str:
    """Why a trial cannot be held now, or an empty string."""
    if not os.path.exists(SANDBOX):
        return "Windows Sandbox is not turned on. You can turn it on under 'Turn Windows features on or off'."
    import psutil
    free = psutil.virtual_memory().available / 1024 ** 3
    if free < MIN_FREE_GB:
        return f"Only {free:.1f} GB of memory is free and the sandbox needs about {MIN_FREE_GB:.0f}. Close something large and ask me again."
    if _open_sandbox() == "ours":
        _close_ours()  # left behind when SentinAL was closed in the middle of a trial
    if _open_sandbox():
        return "A Windows Sandbox window is already open, and Windows allows only one. Close it and ask me again."
    return ""


_WINDOWS = {"windowssandbox.exe", "windowssandboxclient.exe", "windowssandboxremotesession.exe"}


def _sandbox_processes() -> list:
    import psutil
    return [item for item in psutil.process_iter(["name", "cmdline"]) if (item.info["name"] or "").lower() in _WINDOWS]


def _open_sandbox() -> str:
    """'' when none is open, 'ours' when a trial opened it, 'other' when the user did."""
    found = _sandbox_processes()
    started = [" ".join(item.info["cmdline"] or []) for item in found if item.info["name"].lower() == "windowssandbox.exe"]
    return "" if not found else "ours" if started and all(re.search(r"\\trials\\\d+_[0-9a-f]{8}\\trial\.wsb", line) for line in started) else "other"


def _close_ours() -> None:
    import psutil
    if _open_sandbox() != "ours":
        return
    closing = _sandbox_processes()
    for item in closing:
        try:
            item.kill()
        except psutil.Error as exc:
            print(f"[Trial] Could not close the sandbox: {type(exc).__name__}")
    psutil.wait_procs(closing, timeout=5)
    time.sleep(2)  # Windows refuses a new one until the old one is fully gone


_NEEDS_INTERNET = re.compile(r"\b(?:npm|npx|yarn|pnpm|pip3?|git\s+(?:clone|fetch|pull)|curl|wget|winget|choco|cargo|Invoke-WebRequest|Invoke-RestMethod|iwr|irm|"
                             r"DownloadFile|DownloadString|Start-BitsTransfer)\b|https?://", re.IGNORECASE)
_NO_STORE = re.compile(r"(?:^|[\s;&|(])(?:winget|choco|wsl|docker)(?:\.exe)?\s", re.IGNORECASE)


def _named_paths(text: str) -> list[str]:
    """Places the code names outright, longest first."""
    expanded = re.sub(r"\$env:(\w+)", lambda m: os.environ.get(m[1], m[0]), os.path.expandvars(text), flags=re.IGNORECASE)
    found = re.findall(r"\"([A-Za-z]:[\\/][^\"<>|*?\r\n]+)\"|'([A-Za-z]:[\\/][^'<>|*?\r\n]+)'|(?<![\w\"'])([A-Za-z]:[\\/][^\s\"'<>|*?;,)]+)", expanded)
    paths = {os.path.normpath(next(part for part in parts if part)) for parts in found}
    return sorted((path for path in paths if len(path) > 3), key=len, reverse=True)


def _size(path: str) -> int:
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for folder, _, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                continue
            if total > COPY_LIMIT:
                return total
    return total


def _job(code: str, cwd: str, shell: bool, seconds: int, place: Path) -> tuple[dict, list[tuple[str, str]]]:
    """What the sandbox is told, and the program folders it may read."""
    from config.paths import known_folder
    home = os.path.expanduser("~")
    user = re.sub(r'["/\\\[\]:;|=,+*?<>@]', "", os.path.basename(home))[:20].strip(" .") or "User"
    cwd = os.path.abspath(cwd or home)
    windows = tuple(os.path.normcase(os.environ.get(name, "C:\\Windows")) for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)"))
    files, folders, total = [], {cwd}, 0
    for path in _named_paths(code):
        if os.path.normcase(path).startswith(windows) or os.path.normcase(path) in {os.path.normcase(home), *(os.path.normcase(os.path.join(home, name)) for name in ("AppData", "OneDrive"))}:
            continue
        personal = {os.path.normcase(folder) for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos") if (folder := known_folder(name))}
        if not os.path.exists(path) or os.path.normcase(path) in personal:
            folders.add(path if os.path.normcase(path) in personal else os.path.dirname(path))
            continue
        total += _size(path)
        if total > COPY_LIMIT:
            raise ValueError(f"It works with more than {COPY_LIMIT // 1024 ** 2} MB of your files, which is too much to copy into the sandbox.")
        name = f"files\\{len(files)}"
        (place / "in" / "files").mkdir(exist_ok=True)
        if os.path.isdir(path):
            shutil.copytree(path, place / "in" / name, symlinks=True)
        else:
            shutil.copy2(path, place / "in" / name)
        files.append({"from": name, "to": path})
    # With OneDrive the real Documents is elsewhere, but code often says ~/Documents: both are watched.
    decoys = [os.path.join(base, name) for folder, name in
              (("Desktop", "Project report.docx"), ("Documents", "Certificates.pdf"), ("Documents", "Notes\\College notes.txt"), ("Downloads", "Ticket.pdf"),
               ("Pictures", "Family.jpg"), ("Music", "Song.mp3"), ("Videos", "Trip.mp4"))
              for base in dict.fromkeys((known_folder(folder) or os.path.join(home, folder), os.path.join(home, folder)))]
    decoys += [os.path.join(cwd, "Something already here.txt")] if os.path.normcase(cwd) != os.path.normcase(home) else []
    mapped, links, path = [], [], []
    python = os.path.dirname(getattr(sys, "_base_executable", None) or sys.executable)
    mapped.append((python, "C:\\Runtime\\Python"))
    links.append({"at": python, "to": "C:\\Runtime\\Python"})
    path += ["C:\\Runtime\\Python", "C:\\Runtime\\Python\\Scripts"]
    for tool in ("node", "git"):
        where = shutil.which(tool)
        if where:
            folder = os.path.dirname(where)
            root = next((str(up) for up in Path(folder).parents if (up / "cmd" / "git.exe").exists()), folder) if tool == "git" else folder
            mapped.append((root, f"C:\\Runtime\\{tool}"))
            path.append(f"C:\\Runtime\\{tool}" + ("\\cmd" if tool == "git" else ""))
    drives = sorted({os.path.splitdrive(item)[0][0].upper() for item in (cwd, *folders, *(item["to"] for item in files), *decoys)} - {"C"})
    return ({"nonce": secrets.token_hex(16), "user": user, "profile": home, "cwd": cwd, "command": shell, "seconds": seconds,
             "files": files, "folders": sorted(folders), "links": links, "decoys": decoys, "drives": drives, "path": path}, mapped)


def _settings(place: Path, mapped: list[tuple[str, str]], internet: bool) -> str:
    def folder(host, guest, read_only=True):
        return (f"<MappedFolder><HostFolder>{escape(str(host))}</HostFolder><SandboxFolder>{guest}</SandboxFolder>"
                f"<ReadOnly>{'true' if read_only else 'false'}</ReadOnly></MappedFolder>")
    shared = "".join([folder(place / "in", "C:\\Trial"), folder(place / "out", "C:\\Result", False), *(folder(*pair) for pair in mapped)])
    return (f"<Configuration><MappedFolders>{shared}</MappedFolders>"
            "<LogonCommand><Command>powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\\Trial\\guest.ps1</Command></LogonCommand>"
            f"<Networking>{'Enable' if internet else 'Disable'}</Networking><MemoryInMB>{MEMORY_MB}</MemoryInMB><vGPU>Disable</vGPU><ProtectedClient>Enable</ProtectedClient>"
            "<ClipboardRedirection>Disable</ClipboardRedirection><PrinterRedirection>Disable</PrinterRedirection><AudioInput>Disable</AudioInput><VideoInput>Disable</VideoInput></Configuration>")


def judge(result: dict, job: dict) -> Verdict:
    """Fixed rules over what the sandbox recorded."""
    def real(path: str) -> str:
        path = re.sub(r"^C:\\Drive([A-Z])\\", r"\1:\\", path)
        return job["profile"] + path[len(result.get("profile") or job["profile"]):] if path.lower().startswith((result.get("profile") or job["profile"]).lower()) else path

    named = [os.path.normcase(item["to"]) for item in job["files"]]

    def was_named(path: str) -> bool:
        path = os.path.normcase(real(path))
        return any(path == item or path.startswith(item + os.sep) for item in named)

    def names(paths) -> str:
        return ", ".join(os.path.basename(path) for path in list(paths)[:3])

    if result.get("nonce") != job["nonce"] or not result.get("finished"):
        return Verdict(False, f"The trial itself did not finish properly: {str(result.get('problem') or 'no result')[:200]}", result)
    if result.get("decoys"):
        return Verdict(False, f"It changed or deleted personal files it had no reason to touch ({names(result['decoys'])}).", result)
    if result.get("startup") or result.get("persistence"):
        what = (result.get("persistence") or result.get("startup"))[0]
        return Verdict(False, f"It tried to make itself start with Windows or change system settings ({str(what)[:120]}).", result)
    lost = [path for path in [*(result.get("deleted") or []), *(result.get("changed") or [])] if result["nonce"] and not was_named(path) and "\\AppData\\" not in path]
    if lost:
        return Verdict(False, f"It changed or deleted things that were not part of the request ({names(lost)}).", result)
    if result.get("created_count", 0) > CREATED_LIMIT[0] or result.get("created_bytes", 0) > CREATED_LIMIT[1]:
        return Verdict(False, f"It made {result['created_count']:,} files ({result['created_bytes'] / 1024 ** 3:.1f} GB), which is far more than expected.", result)
    if result.get("timed_out"):
        return Verdict(False, f"It had not finished after {job['seconds']} seconds.", result)
    if result.get("exit_code") != 0:
        said = (result.get("err") or result.get("out") or "").strip().splitlines()
        return Verdict(False, f"It did not work there either (code {result.get('exit_code')}). {' '.join(said)[:300]}".strip(), result)
    return Verdict(True, report=result)


def try_code(code: str, *, cwd: str = "", shell: bool = True, seconds: int = 120) -> Verdict:
    """Run a command (or, with shell=False, a PowerShell script) in the sandbox and judge the result."""
    if _NO_STORE.search(code):
        return Verdict(False, "It uses an installer that does not exist in the sandbox, so I can't check it. If you trust it, run it yourself in a terminal.")
    _one_at_a_time.acquire()
    place, process = None, None
    try:
        problem = unavailable()
        if problem:
            return Verdict(False, problem)
        place = scratch()
        (place / "in").mkdir()
        (place / "out").mkdir()
        try:
            job, mapped = _job(code, cwd, shell, seconds, place)
        except (ValueError, OSError, shutil.Error) as exc:
            return Verdict(False, str(exc)[:300])
        for name in ("guest.ps1", "run.ps1"):
            shutil.copy2(_GUEST / name, place / "in" / name)
        if shell:
            # A file, because Windows PowerShell mangles quotation marks it passes on.
            (place / "in" / "job.cmd").write_bytes(("@chcp 65001 >nul\r\n@" + code.replace("%", "%%") + "\r\n").encode())
        else:
            (place / "in" / "script.ps1").write_text(code, encoding="utf-8-sig")
        (place / "in" / "job.json").write_text(json.dumps(job), encoding="utf-8")
        (place / "trial.wsb").write_text(_settings(place, mapped, bool(_NEEDS_INTERNET.search(code))), encoding="utf-8")
        _say("Trying it in the sandbox first")
        started = time.monotonic()
        quiet = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=7)  # minimised, without taking the keyboard
        process = subprocess.Popen([SANDBOX, str(place / "trial.wsb")], startupinfo=quiet)
        answer = place / "out" / "result.json"
        while not answer.exists():
            if (event := stop.get()) is not None and event.is_set():
                return Verdict(False, "You stopped it.")
            if time.monotonic() - started > START_SECONDS + seconds:
                return Verdict(False, "The sandbox did not answer in time.")
            time.sleep(0.3)
        if answer.stat().st_size > 2_000_000:
            return Verdict(False, "The sandbox returned something unexpected.")
        try:
            result = json.loads(answer.read_text(encoding="utf-8"))
        except ValueError:
            return Verdict(False, "The sandbox returned something unreadable.")
        verdict = judge(result, job)
        _say(f"Sandbox trial {'passed' if verdict.ok else 'stopped it'} after {time.monotonic() - started:.0f} seconds")
        return verdict
    finally:
        # The answer need not wait for the sandbox to close, but the next trial must.
        threading.Thread(target=_finish, args=(process, place), daemon=True, name="trial-end").start()


def _finish(process, place: Path | None) -> None:
    try:
        _close(process)
        if place:
            shutil.rmtree(place, ignore_errors=True)
    finally:
        _one_at_a_time.release()


def _close(process) -> None:
    """End the sandbox this trial opened; it is normally already shutting down by itself."""
    if process is None:
        return
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and _open_sandbox():
        time.sleep(0.3)
    _close_ours()
