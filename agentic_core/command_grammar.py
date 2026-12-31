"""Conservative single-command grammar. A match is syntax evidence, not calibrated confidence."""
import re


def explicit_intent(prompt: str) -> str | None:
    text = prompt.strip().casefold().rstrip('.!?')
    text = re.sub(r'^(?:(?:hey\s+)?jarvis[, ]+|(?:please|hey)[, ]+)', '', text)
    text = re.sub(r'\s+please$', '', text)
    # Negation, quotations, and multiple actions require full interpretation.
    if re.search(r'\b(?:not|never|don\W?t|and|then|afterwards|instead)\b|["\n;]', text):
        return None
    app = r'(?:chrome|notepad|calculator|calc|firefox|edge|paint|spotify|terminal|powershell|vlc)'
    if re.fullmatch(r'(?:open|launch|start|run|bring up)\s+(?:the\s+)?' + app, text):
        return 'ApplicationLaunchIntent'
    if re.fullmatch(r'(?:go to|visit|browse to|navigate to|take me to)\s+.+', text):
        return 'WebNavigationIntent'
    if re.fullmatch(r'open\s+https?://\S+', text):
        return 'WebNavigationIntent'
    if re.fullmatch(r'(?:search(?: the web| online)?(?: for)?|look up|research|google)\s+.+', text):
        return 'InformationRetrievalIntent'
    if re.fullmatch(r'(?:remind me to|set (?:an?|the) (?:alarm|timer)|schedule a reminder)\s+.+', text):
        return 'SchedulerIntent'
    if re.fullmatch(r'(?:pause|resume|stop|mute|unmute)(?: (?:the )?(?:music|playback|video|audio))?', text):
        return 'MediaControlIntent'
    if re.fullmatch(r'(?:skip to (?:the )?)?(?:next|previous) (?:song|track)', text):
        return 'MediaControlIntent'
    if re.fullmatch(r'(?:show|list)(?: me)?(?: the| all)?(?: running)? (?:processes|programs|applications)', text):
        return 'ProcessManagementIntent'
    return None
