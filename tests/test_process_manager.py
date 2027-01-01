"""
tests/test_process_manager.py
Unit tests for capabilities/system/process_manager.py.
Mocks subprocess.run — never lists or kills real processes.
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import subprocess
from unittest.mock import patch, MagicMock
from capabilities.system.process_manager import list_processes, kill_process


_ROWS = [("notepad.exe", 1234), ("chrome.exe", 5678)]
_RUNNING = "capabilities.system.process_manager._running"


class TestListProcesses:

    @patch(_RUNNING, return_value=_ROWS)
    def test_no_filter_returns_all_processes(self, _):
        result = list_processes()
        assert [(item["name"], item["pid"]) for item in result] == _ROWS
        assert result.available

    @patch(_RUNNING, return_value=_ROWS)
    def test_filter_matches_substring_case_insensitive(self, _):
        assert [item["name"] for item in list_processes("CHROME")] == ["chrome.exe"]

    @patch(_RUNNING, return_value=_ROWS)
    def test_filter_no_match_returns_empty(self, _):
        result = list_processes("nonexistent_app")
        assert result == [] and result.available

    @patch(_RUNNING, side_effect=OSError("access denied"))
    def test_failure_returns_empty_list_marked_unavailable(self, _):
        result = list_processes()
        assert result == [] and not result.available

    def test_memory_is_reported_when_asked_for(self):
        own = [item for item in list_processes(with_memory=True) if item["pid"] == os.getpid()]
        assert own and own[0]["mem_kb"].endswith(" K")



class TestKillProcess:

    def test_empty_target_returns_error(self):
        result = kill_process("")
        assert result.startswith("ERROR")

    def test_protected_process_blocked(self):
        result = kill_process("explorer.exe")
        assert "protected OS process" in result

    def test_protected_process_blocked_without_exe_suffix(self):
        result = kill_process("winlogon")
        assert "protected OS process" in result

    @patch("subprocess.run")
    def test_successful_kill_by_name(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="SUCCESS", stderr="")
        result = kill_process("notepad.exe")
        assert "terminated successfully" in result
        args = mock_run.call_args[0][0]
        assert "/IM" in args

    @patch("subprocess.run")
    def test_successful_kill_by_pid(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="SUCCESS", stderr="")
        result = kill_process("4321")
        assert "terminated successfully" in result
        args = mock_run.call_args[0][0]
        assert "/PID" in args

    @patch("subprocess.run")
    def test_taskkill_failure_returns_message(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="not found")
        result = kill_process("nonexistent.exe")
        assert "Could not terminate" in result

    @patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="taskkill", timeout=10))
    def test_timeout_returns_error(self, mock_run):
        result = kill_process("notepad.exe")
        assert result.startswith("ERROR")
        assert "timed out" in result

    @patch("subprocess.run", side_effect=RuntimeError("boom"))
    def test_unexpected_exception_returns_error(self, mock_run):
        result = kill_process("notepad.exe")
        assert result.startswith("ERROR")
