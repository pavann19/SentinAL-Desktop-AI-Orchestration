"""What may leave the computer, and what may run twice."""
import ast
import asyncio
import logging
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from config.settings import BrainConfig
from system_services.privacy_router import PrivacyRouter

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [
    path for folder in ("agentic_core", "capabilities", "config", "interfaces", "system_services")
    for path in (ROOT / folder).rglob("*.py")
] + [ROOT / "main.py"]


def _calls(*names):
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", None))
                if name in names:
                    yield path, node


def test_the_privacy_check_is_never_given_a_fixed_label():
    offenders = [
        f"{path.name}:{node.lineno}" for path, node in _calls("_get_routing_llm", "get_routed_llm")
        if node.args and isinstance(node.args[0], ast.Constant)
    ]
    assert offenders == []


def test_only_the_privacy_router_path_creates_a_cloud_model():
    offenders = [f"{path.name}:{node.lineno}" for path, node in _calls("get_cloud_llm")
                 if path.name != "settings.py"]
    assert offenders == []


@pytest.fixture
def models(monkeypatch):
    cloud, local = MagicMock(name="cloud"), MagicMock(name="local")
    local.invoke.return_value = MagicMock(content="playpause")
    monkeypatch.setattr(BrainConfig, "get_cloud_llm", lambda **kwargs: cloud)
    monkeypatch.setattr(BrainConfig, "get_local_llm", lambda **kwargs: local)
    return cloud, local


def test_personal_text_in_a_command_never_reaches_the_cloud_model(models, monkeypatch):
    from capabilities.system import media_control

    cloud, local = models
    monkeypatch.setattr(media_control, "pyautogui", MagicMock())
    media_control.handle_media_control("", "my password is hunter2, pause the music")

    cloud.invoke.assert_not_called()
    local.invoke.assert_called_once()


@pytest.mark.parametrize("text", [
    "tell Jane I have diabetes", "I live at 12 Baker Street", "my date of birth is 4 March 1999",
    "my passport number is K1234567", "my aadhaar is 1234 5678 9012", "call +91 98765 43210",
    "password: hunter2", "my pwd is hunter2", "use ghp_" + "a1B2" * 9, "key sk-proj-" + "a1B2" * 10,
    "AKIAABCDEFGHIJKLMNOP", "my salary is 52000", "mein Passwort ist geheim",
])
def test_personal_details_stay_local(text):
    assert PrivacyRouter().analyze(text)["route"] == "local"


@pytest.mark.parametrize("text", [
    "open notepad", "search for the weather in Berlin", "play some jazz", "what is a desktop app",
])
def test_ordinary_commands_may_still_use_the_cloud(text):
    assert PrivacyRouter().analyze(text)["route"] == "cloud"


def test_the_audit_log_does_not_keep_the_text(caplog):
    with caplog.at_level(logging.INFO, logger="PrivacyAudit"):
        PrivacyRouter().analyze("my password is hunter2")
        PrivacyRouter().analyze("search for jazz records")
    assert "hunter2" not in caplog.text and "jazz" not in caplog.text


def _run_confirmed(steps):
    from tests.dispatch_support import execute_confirmed_pipeline

    return execute_confirmed_pipeline(steps)


def test_a_failing_shell_command_runs_once_and_is_reported(monkeypatch):
    from agentic_core import executor

    process = MagicMock(returncode=1)
    process.communicate.return_value = ("", "network unreachable")
    popen = MagicMock(return_value=process)
    monkeypatch.setattr(executor.subprocess, "Popen", popen)

    result = _run_confirmed([{"intent": "GeneralizedOSIntent",
                              "actions": [{"type": "shell", "payload": "echo send-report"}]}])

    assert result.startswith("ERROR"), result
    assert "network unreachable" in result
    assert popen.call_count == 1


def test_a_step_that_raises_is_not_repeated(monkeypatch):
    from agentic_core import executor

    launches = MagicMock(side_effect=RuntimeError("failed after acting"))
    monkeypatch.setattr(executor.webbrowser, "open", launches)

    result = _run_confirmed([{"intent": "WebNavigationIntent", "target": "github"}])

    assert result.startswith("ERROR"), result
    assert launches.call_count == 1


def test_an_unconfirmed_result_is_not_replayed_by_default(monkeypatch):
    from agentic_core import executor
    from capabilities.system import postcondition_observer as observer

    runs = []
    monkeypatch.setattr(executor, "execute_pipeline", lambda steps, cancel_event=None: runs.append(1) or "ok")
    monkeypatch.setattr(observer, "observe_postcondition", lambda expected: observer.Observation(
        verified=False, tier_used="window", confidence=1.0, latency_ms=1.0, detail="not seen"))

    observed = executor.execute_pipeline_observed([{"intent": "WebNavigationIntent", "target": "github"}])

    assert observed["failure_category"] == "postcondition_mismatch"
    assert len(runs) == 1


async def test_planning_does_not_run_on_the_event_loop(monkeypatch):
    from agentic_core import processor
    from capabilities.system.api_wrapper import process_command

    threads = []

    def plan(prompt, autonomous=False):
        threads.append(threading.current_thread())
        return [{"intent": "UnknownIntent", "target": "stop here"}]

    monkeypatch.setattr(processor, "extract_intent", plan)
    await asyncio.wait_for(process_command("anything"), timeout=30)

    assert threads and threads[0] is not threading.current_thread()
