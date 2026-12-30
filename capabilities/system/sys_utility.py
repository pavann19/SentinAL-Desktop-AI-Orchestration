import re
import subprocess


# A negated or reversed command is refused: matching it to its opposite would act
# against the request.
_REVERSALS = re.compile(r"\b(?:don'?t|do not|never|not|unmute|disable|turn off|switch off)\b")
_MINE = r"(?:(?:the|my)\s+)?"
_ACTION_PATTERNS = {
    "recycle_bin": rf"\brecycle_bin\b|\b(?:empty|clear)\s+{_MINE}recycle bin\b",
    "dark_mode": r"\bdark[_ ](?:mode|theme)\b",
    "light_mode": r"\blight[_ ](?:mode|theme)\b",
    "mute_mic": rf"\bmute_mic\b|\bmute\s+{_MINE}(?:mic|microphone)\b",
    "brightness_down": (
        rf"\bbrightness_down\b|\bbrightness down\b|\bdim\s+{_MINE}(?:screen|brightness)\b"
        rf"|\b(?:lower|reduce|decrease|turn down)\s+{_MINE}(?:screen\s+)?brightness\b"
        rf"|\bturn\s+{_MINE}brightness down\b"
    ),
}


def _matching_actions(text: str) -> list[str]:
    return [action for action, pattern in _ACTION_PATTERNS.items() if re.search(pattern, text)]


def resolve_system_action(target: str, prompt: str = "") -> str:
    """Resolve supported utility commands without a model choosing a side effect."""
    name = (target or "").strip().lower()
    command = (prompt or "").strip().lower()
    if _REVERSALS.search(name) or _REVERSALS.search(command):
        return "unknown"
    # The target may be a bare noun ("recycle bin"), leaving the verb in the prompt.
    matches = _matching_actions(name) or _matching_actions(command)
    return matches[0] if len(matches) == 1 else "unknown"


def handle_sys_utility(target: str, prompt: str = "") -> str:
    """Execute a recognized utility action; unsupported or ambiguous commands fail."""
    request = (target or "").strip() or (prompt or "").strip()
    if not request:
        return "ERROR: I didn't catch which system setting you wanted to change."
    target = request

    # Use the same deterministic resolution as the authorization fingerprint.
    action = resolve_system_action(target, prompt)

    print(f"[SysUtility] Understood action: {action}")

    if action == "recycle_bin":
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", "Clear-RecycleBin -Force"], check=True)
            return "I have physically emptied the recycle bin."
        except Exception as e:
            return f"ERROR: Failed to empty recycle bin: {e}"
            
    elif action == "dark_mode":
        try:
            cmd = 'Set-ItemProperty -Path HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize -Name AppsUseLightTheme -Value 0; Set-ItemProperty -Path HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize -Name SystemUsesLightTheme -Value 0'
            subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=True)
            return "Windows Dark mode has been enabled."
        except Exception:
            return "ERROR: Failed to enable dark mode via PowerShell."
            
    elif action == "light_mode":
        try:
            cmd = 'Set-ItemProperty -Path HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize -Name AppsUseLightTheme -Value 1; Set-ItemProperty -Path HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize -Name SystemUsesLightTheme -Value 1'
            subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=True)
            return "Windows Light mode has been enabled."
        except Exception:
            return "ERROR: Failed to enable light mode via PowerShell."
            
    elif action == "mute_mic":
        # Requires nircmd or a complex C# bridge, simulating a generic response for Phase 1
        return "ERROR: Microphone mute isn't implemented — it needs an external dependency. Nothing was changed."
        
    elif action == "brightness_down":
        # Can use WMI, but keeping it simple for now
        return "ERROR: Brightness control isn't implemented — it needs WMI permissions. Nothing was changed."
        
    else:
        return f"ERROR: I don't know how to perform that system action yet: {action}"
