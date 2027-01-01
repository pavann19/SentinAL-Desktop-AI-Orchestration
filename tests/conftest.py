"""Keep the user's saved profile out of tests, and one test's conversation out of the next."""
import os

import httpx
import pytest

_AI_HOSTS = ("groq.com", "openrouter.ai")


def _no_real_ai(send):
    """Tests must never spend the user's daily AI requests, so those services are unreachable here."""
    def guarded(self, request, *args, **kwargs):
        if request.url.host.endswith(_AI_HOSTS):
            if os.environ.get("SENTINAL_TEST_AI_LOG"):
                with open(os.environ["SENTINAL_TEST_AI_LOG"], "a", encoding="utf-8") as log:
                    log.write(os.environ.get("PYTEST_CURRENT_TEST", "?") + "\n")
            raise httpx.ConnectError("The AI service is blocked in tests.", request=request)
        return send(self, request, *args, **kwargs)
    return guarded


httpx.Client.send = _no_real_ai(httpx.Client.send)
httpx.AsyncClient.send = _no_real_ai(httpx.AsyncClient.send)


@pytest.fixture(autouse=True)
def _no_real_sandbox():
    """A real sandbox takes a minute and there can be only one; deleted test files stay out of the user's Recycle Bin."""
    from agentic_core import trial
    real = trial.try_code, trial.recycle
    trial.try_code = lambda *args, **kwargs: trial.Verdict(True)
    trial.recycle = lambda path: trial._remove(path) or True
    yield real
    trial.try_code, trial.recycle = real


@pytest.fixture(autouse=True)
def _fresh_conversation(tmp_path):
    before = os.environ.get("SENTINAL_AGENT")
    os.environ["SENTINAL_AGENT"] = "false"  # tests of the agent turn it on themselves
    from agentic_core import answers, dialogue, goals, waiting
    from capabilities.personal import profile
    # Not monkeypatch: sharing it here would delay its undo past other fixtures' own checks.
    real, profile.PATH = profile.PATH, str(tmp_path / "profile.json")
    kept = {module: module._path for module in (answers, waiting)}
    for module in kept:
        module._path = lambda name=module.__name__.rpartition(".")[2]: str(tmp_path / f"{name}.json")
    goals_path, goals._path = goals._path, lambda: str(tmp_path / "goals.json")
    outside = {name: os.environ.pop(name) for name in list(os.environ) if name.startswith(("SENTINAL_BACKUP_", "SENTINAL_EMAIL_"))}
    dialogue.clear()
    yield
    goals._path = goals_path
    for module, path in kept.items():
        module._path = path
    os.environ.update(outside)
    dialogue.clear()
    profile.PATH = real
    if before is None:
        os.environ.pop("SENTINAL_AGENT", None)
    else:
        os.environ["SENTINAL_AGENT"] = before
