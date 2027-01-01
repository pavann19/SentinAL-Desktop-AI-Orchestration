import re

import pyautogui

_TENS = {"ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "zero": 0,
         "half": 50, "full": 100, "max": 100, "maximum": 100, "minimum": 0}


def _requested_level(text: str) -> int | None:
    """The exact level in "set volume to 20 percent", or None for a relative request."""
    if not re.search(r"\bvolume\b|\bsound\b", text) or re.search(r"\bby\b", text):
        return None
    words = "|".join(_TENS)
    match = (re.search(rf"\b(?:to|at)\s+(?:a\s+|an\s+|one\s+)?(\d{{1,3}}|{words})\b", text)
             or re.search(rf"\b(?:volume|sound)\s+(\d{{1,3}}|{words})\b", text)
             or re.search(r"\b(full|max|maximum|half)\s+(?:volume|sound)\b", text))
    if not match:
        return None
    value = match.group(1)
    return _TENS[value] if value in _TENS else int(value)


def _keyword_action(text: str) -> str | None:
    """Common phrasings with one meaning; None leaves the request to the model."""
    if re.search(r"\b(?:mic|microphone)\b", text):
        return None
    if re.search(r"\bunmute\b", text):
        return "unmute"
    if re.search(r"\bmute\b", text):
        return "mute"
    if re.search(r"\bvolume\b|\bsound\b|\bturn it\b|\blouder\b|\bquieter\b|\bsofter\b", text):
        up = re.search(r"\b(?:up|raise|increase|louder|higher)\b", text)
        down = re.search(r"\b(?:down|lower|decrease|reduce|quieter|softer)\b", text)
        if bool(up) != bool(down):
            return "volumeup" if up else "volumedown"
    if re.fullmatch(r"(?:please\s+)?(?:pause|resume)(?:\s+(?:the|this|my))?(?:\s+(?:music|song|video|track|playback))?[.!]?", text):
        return "playpause"
    if re.search(r"\b(?:next|skip)\b.*\b(?:song|track|video)\b", text):
        return "nexttrack"
    if re.search(r"\b(?:previous|last)\b.*\b(?:song|track|video)\b", text):
        return "prevtrack"
    return None


def _speaker():
    # Commands run on worker threads, where COM is not set up yet.
    import comtypes
    comtypes.CoInitialize()
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers().EndpointVolume


def _set_level(level: int) -> str:
    if not 0 <= level <= 100:
        return "ERROR: Volume must be between 0 and 100 percent."
    try:
        speaker = _speaker()
        speaker.SetMasterVolumeLevelScalar(level / 100, None)
        if level and speaker.GetMute():
            speaker.SetMute(0, None)
        actual = round(speaker.GetMasterVolumeLevelScalar() * 100)
    except Exception as e:
        return f"ERROR: I couldn't set the volume: {e}"
    if abs(actual - level) > 1:
        return f"ERROR: I asked for {level} percent but the volume is {actual} percent."
    return f"Volume is now {actual} percent."


def _set_mute(muted: bool) -> str:
    # The mute key toggles, so "unmute" would mute a speaker that is already on.
    try:
        speaker = _speaker()
        speaker.SetMute(int(muted), None)
        actual = bool(speaker.GetMute())
    except Exception as e:
        return f"ERROR: I couldn't change mute: {e}"
    if actual != muted:
        return "ERROR: Windows did not change the mute setting."
    return "Sound is muted." if muted else "Sound is on."


def handle_media_control(target: str, prompt: str) -> str:
    """
    Handles volume control and media playback.
    Exact levels, mute and common phrasings are resolved directly; the LLM reads the rest.
    """
    prompt_text = prompt if prompt else target
    if not prompt_text:
        return "I couldn't understand the media command."

    text = prompt_text.lower().strip()
    level = _requested_level(text)
    if level is not None:
        return _set_level(level)
    action = _keyword_action(text)
    if action in ("mute", "unmute"):
        return _set_mute(action == "mute")

    if action is None:
        # _get_routing_llm() stays INSIDE the try: a fetch failure must return the same
        # honest error as an .invoke() failure instead of propagating.
        try:
            from agentic_core.processor import _get_routing_llm
            llm = _get_routing_llm(prompt_text, "Media Action Classification")
            classification_prompt = (
                f"You are a Media Controller. Classify this user command: '{prompt_text}'.\n"
                "Must output EXACTLY ONE of these strings: 'volumeup', 'volumedown', 'volumemute', 'playpause', 'nexttrack', 'prevtrack'.\n"
                "If it doesn't match perfectly, pick the closest one. Output nothing else."
            )
            resp = llm.invoke([("system", classification_prompt)])
            action = resp.content.strip().lower()
        except Exception as e:
            print(f"[Media Controller] LLM Classification failed: {e}")
            return f"ERROR: Failed to understand media command: {e}"

    print(f"[Media Controller] Understood action: {action}")

    valid_actions = ['volumeup', 'volumedown', 'volumemute', 'playpause', 'nexttrack', 'prevtrack']
    if action not in valid_actions:
        return f"ERROR: I received an invalid media action: {action}"
    try:
        # For volume up/down, press it multiple times for a noticeable difference
        if action in ['volumeup', 'volumedown']:
            pyautogui.press(action, presses=5)
        else:
            pyautogui.press(action)
    except Exception as e:
        return f"ERROR: Failed to execute physical media key: {e}"
    return {"volumeup": "Volume up.", "volumedown": "Volume down.", "volumemute": "Mute toggled.",
            "playpause": "Play or pause sent.", "nexttrack": "Next track.", "prevtrack": "Previous track."}[action]
