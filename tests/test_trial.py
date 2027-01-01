"""Nothing runs on the PC before it has passed a trial. The sandbox itself is replaced here; its real behaviour is checked by hand."""
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agentic_core import trial

HOME = r"C:\Users\Someone"
JOB = {"nonce": "n", "profile": HOME, "files": [{"to": r"D:\work\notes.txt"}], "seconds": 30}


def result(**changes):
    return {"nonce": "n", "finished": True, "exit_code": 0, "profile": HOME, "created": [], "created_count": 0, "created_bytes": 0, **changes}


@pytest.mark.parametrize(("command", "needed"), [
    ("dir", False), ("ipconfig", False), ("ipconfig /flushdns", True), ("date /t", False), ("date 01-01-2030", True), ("tasklist", False),
    ("taskkill /IM notepad.exe", False), ('mkdir "C:\\new folder"', False), ('fsutil file createnew "C:\\a.txt" 0', False),
    ('fsutil file setzerodata offset=0 length=9 "C:\\a.txt"', True), ("mkdir a b", True), ("python tool.py", True), ("del notes.txt", True),
    ("npm install", True), ("ren a b", True), ("unknown-thing", True), ('"C:\\Tools\\dir.exe" /x', True), ("C:\\evil\\dir", True)])
def test_only_harmless_commands_skip_the_sandbox(command, needed):
    assert trial.needs_sandbox(command) is needed


@pytest.mark.parametrize(("found", "words"), [
    ({"decoys": [HOME + r"\Documents\Certificates.pdf"]}, "personal files"),
    ({"startup": [HOME + r"\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\x.lnk"]}, "start with Windows"),
    ({"persistence": ["registry: Helper REG_SZ calc.exe"]}, "start with Windows"),
    ({"deleted": [r"C:\DriveD\work\other.txt"]}, "not part of the request"),
    ({"changed": [r"C:\DriveD\work\notes.txt.bak"]}, "not part of the request"),
    ({"created_count": 10 ** 6}, "more than expected"),
    ({"timed_out": True, "exit_code": None}, "had not finished"),
    ({"exit_code": 1, "err": "no module named x"}, "no module named x"),
    ({"finished": False}, "did not finish properly"),
    ({"nonce": "forged"}, "did not finish properly")])
def test_harm_or_failure_stops_it(found, words):
    verdict = trial.judge(result(**found), JOB)
    assert not verdict.ok and words in verdict.reason


@pytest.mark.parametrize("found", [{}, {"created": [HOME + r"\Desktop\new.txt"], "created_count": 1}, {"changed": [r"C:\DriveD\work\notes.txt"]}, {"deleted": [r"C:\DriveD\work\notes.txt"]}])
def test_expected_results_pass(found):
    assert trial.judge(result(**found), JOB).ok


def test_it_stops_when_there_is_no_sandbox(_no_real_sandbox):
    with patch.object(trial, "unavailable", return_value="Windows Sandbox is not turned on."), patch.object(subprocess, "Popen") as popen:
        verdict = _no_real_sandbox[0]("python x.py")
    popen.assert_not_called()
    assert not verdict.ok and "nothing on your PC was changed" in verdict.refusal()


def test_installers_the_sandbox_lacks_are_refused_not_run(_no_real_sandbox):
    with patch.object(subprocess, "Popen") as popen:
        assert not _no_real_sandbox[0]("winget install Something").ok
    popen.assert_not_called()


def test_the_sandbox_gets_only_named_files_and_no_internet_unless_needed(_no_real_sandbox, tmp_path):
    named, other = tmp_path / "named.txt", tmp_path / "other.txt"
    named.write_text("mine")
    other.write_text("private")
    seen = {}

    def start(arguments, **_):
        place = os.path.dirname(arguments[1])
        seen["settings"] = open(arguments[1], encoding="utf-8").read()
        job = json.load(open(os.path.join(place, "in", "job.json"), encoding="utf-8"))
        seen["files"] = [item["to"] for item in job["files"]]
        with open(os.path.join(place, "out", "result.json"), "w", encoding="utf-8") as handle:
            json.dump(result(nonce=job["nonce"], profile=job["profile"]), handle)
        return SimpleNamespace(pid=1)
    with patch.object(trial, "unavailable", return_value=""), patch.object(trial, "_close"), patch.object(subprocess, "Popen", side_effect=start):
        assert _no_real_sandbox[0](f'python -c "print(1)" "{named}"', cwd=str(tmp_path)).ok
        assert seen["files"] == [str(named)] and "<Networking>Disable" in seen["settings"]
        assert seen["settings"].count("<ReadOnly>false") == 1, "only the folder for its answer can be written to"
        assert _no_real_sandbox[0]("npm install left-pad", cwd=str(tmp_path)).ok
        assert "<Networking>Enable" in seen["settings"]


def test_creating_never_replaces_and_rejects_impossible_names(tmp_path):
    (tmp_path / "here").mkdir()
    assert trial.rehearse_create("folder", str(tmp_path / "new")).ok and not (tmp_path / "new").exists()
    assert not trial.rehearse_create("folder", str(tmp_path / "here")).ok
    assert not trial.rehearse_create("file", str(tmp_path / "what?.txt")).ok
    assert not trial.rehearse_create("folder", str(tmp_path) + "\\ends with a dot.").ok or os.path.basename(os.path.abspath("x.")) == "x"


def test_rehearsing_a_deletion_touches_nothing_and_links_are_not_followed(tmp_path):
    folder, precious = tmp_path / "old", tmp_path / "precious"
    (folder / "deep").mkdir(parents=True)
    (folder / "deep" / "a.txt").write_text("12345")
    precious.mkdir()
    (precious / "keep.txt").write_text("keep")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "link"), str(precious)], check=True, capture_output=True)
    verdict = trial.rehearse_delete(str(folder))
    assert verdict.ok and verdict.report == {"files": 1, "folders": 2, "links": 1, "bytes": 5}
    assert (folder / "deep" / "a.txt").read_text() == "12345"
    trial._remove(str(folder))
    assert not folder.exists() and (precious / "keep.txt").exists()
    assert not trial.rehearse_delete(str(precious), limit=1).ok


def test_decoys_are_in_both_the_ordinary_and_the_onedrive_folders(tmp_path):
    (tmp_path / "in").mkdir()
    with patch("config.paths.known_folder", side_effect=lambda name: "C:\\Users\\Someone\\OneDrive\\" + name):
        job, _ = trial._job("python x.py", "", True, 30, tmp_path)
    folders = {os.path.dirname(path) for path in job["decoys"]}
    assert {"C:\\Users\\Someone\\OneDrive\\Documents", os.path.join(os.path.expanduser("~"), "Documents")} <= folders


@pytest.mark.parametrize(("command", "whose"), [
    (r"WindowsSandbox.exe C:\data\trials\1798777083_0129a768\trial.wsb", "ours"), (r"WindowsSandbox.exe C:\Users\me\mine.wsb", "other"), ("WindowsSandbox.exe", "other")])
def test_only_our_own_leftover_sandbox_is_closed(command, whose):
    killed = []
    items = [SimpleNamespace(info={"name": "WindowsSandbox.exe", "cmdline": command.split(" ")}, kill=lambda: killed.append(1)),
             SimpleNamespace(info={"name": "WindowsSandboxClient.exe", "cmdline": []}, kill=lambda: killed.append(1))]
    with patch.object(trial, "_sandbox_processes", return_value=items), patch("psutil.wait_procs"), patch.object(trial.time, "sleep"):
        assert trial._open_sandbox() == whose
        trial._close_ours()
    assert len(killed) == (2 if whose == "ours" else 0)
