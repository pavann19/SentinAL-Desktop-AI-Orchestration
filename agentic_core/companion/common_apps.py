"""Everyday applications the companion opens by name, without listing them in a workspace.

Only these fixed names resolve, and only to where Windows installs or registers
them: never the search path or the workspace folder."""
from __future__ import annotations

import os

_NAMES = {
    'chrome': 'chrome.exe', 'google chrome': 'chrome.exe', 'edge': 'msedge.exe', 'microsoft edge': 'msedge.exe',
    'firefox': 'firefox.exe', 'brave': 'brave.exe', 'explorer': 'explorer.exe', 'file explorer': 'explorer.exe',
    'notepad': 'notepad.exe', 'calculator': 'calc.exe', 'calc': 'calc.exe', 'paint': 'mspaint.exe',
    'snipping tool': 'snippingtool.exe', 'word': 'winword.exe', 'excel': 'excel.exe',
    'powerpoint': 'powerpnt.exe', 'outlook': 'outlook.exe', 'teams': 'ms-teams.exe', 'vs code': 'code.exe',
    'vscode': 'code.exe', 'visual studio code': 'code.exe', 'spotify': 'spotify.exe', 'discord': 'discord.exe',
}
# Installers that do not always register with Windows.
_INSTALL_PATHS = {
    'code.exe': (r'%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe', r'%ProgramFiles%\Microsoft VS Code\Code.exe'),
    'spotify.exe': (r'%APPDATA%\Spotify\Spotify.exe',),
}


def _registered(executable):
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            value = winreg.QueryValue(hive, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{executable}')
        except OSError:
            continue
        yield value.strip().strip('"')


def find(executable):
    """Absolute path of an installed common application, or None."""
    if os.name != 'nt':
        return None
    candidates = [rf'%WINDIR%\{executable}', rf'%WINDIR%\System32\{executable}', *_registered(executable),
                  *_INSTALL_PATHS.get(executable, ()), rf'%LOCALAPPDATA%\Microsoft\WindowsApps\{executable}']
    for candidate in candidates:
        path = os.path.expandvars(candidate)
        if os.path.isabs(path) and os.path.isfile(path):
            return path
    return None


def common_app(query):
    """The open target for a common application name, or None."""
    name = query.removeprefix('the ').removesuffix(' app').strip()
    if name == 'settings':
        return {'kind': 'url', 'url': 'ms-settings:'}
    path = find(_NAMES[name]) if name in _NAMES else None
    return {'kind': 'app', 'path': path} if path else None
