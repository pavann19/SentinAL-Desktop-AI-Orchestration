"""Backup model, day planning, long-running goals, suggestions, app control, email and events.
No network, real model, mailbox, browser or app is used."""
import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agentic_core import agent, backup_model, day_plan, dialogue, goals, initiative
from capabilities.personal import app_control, calendar_feed, drafts, profile, skills
from capabilities.system.api_wrapper import process_command
from tests.test_agent import FINE, call, on, pursue, script, turn  # noqa: F401 (on is a fixture)


def names(tools):
    return {tool["function"]["name"] for tool in tools}


# ── Backup provider ──────────────────────────────────────────────────────────

@pytest.fixture
def backup(monkeypatch):
    monkeypatch.setenv("SENTINAL_BACKUP_PROVIDER", "openrouter")
    monkeypatch.setenv("SENTINAL_BACKUP_API_KEY", "test-key")
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setattr("config.settings.OFFLINE", False)
    return backup_model.configured()


MAIN = [("k1", "big"), ("k2", "big"), ("k1", "small")]


def test_backup_comes_before_the_weaker_model(backup, monkeypatch):
    order = agent._Models._with_backup
    assert order(MAIN) == [*MAIN[:2], backup, MAIN[2]]
    assert order(MAIN, light=True)[-1] == backup and order(MAIN, hard=True)[0] == MAIN[0]
    monkeypatch.setenv("SENTINAL_BACKUP_FOR_HARD", "true")
    assert order(MAIN, hard=True)[0] == backup
    assert "test-key" not in repr(backup)


def test_backup_never_sees_private_text_unless_allowed(backup, monkeypatch):
    order = agent._Models._with_backup
    assert backup not in order(MAIN, personal=True) and backup not in order(MAIN, personal=True, light=True)
    monkeypatch.setenv("SENTINAL_BACKUP_SHARE_PRIVATE", "true")
    assert backup in order(MAIN, personal=True)


def test_an_address_without_https_is_refused(backup, monkeypatch):
    monkeypatch.setenv("SENTINAL_BACKUP_URL", "http://example.com/v1")
    assert backup_model.configured() is None


def test_backup_takes_over_and_a_refused_key_is_not_retried(backup):
    pool = agent._Models()
    main, second = MagicMock(), MagicMock()
    main.invoke.side_effect = RuntimeError("429 rate limit, try again in 14m2s")
    second.invoke.side_effect = [AIMessage(content="from backup"), RuntimeError("Error code: 401 - bad key")]
    pool._clients = {("k", "m"): main, backup: second}
    with patch.object(pool, "_pairs", return_value=[("k", "m")]):
        assert pool.invoke(["hello"]).content == "from backup"
        with pytest.raises(RuntimeError):
            pool.invoke(["hello"])
        assert pool.wait_minutes() >= 14
    assert main.invoke.call_count == 1 and second.invoke.call_count == 2


def test_reading_private_text_marks_every_later_request(monkeypatch):
    monkeypatch.setenv("SENTINAL_AGENT_SHARE_PRIVATE", "calendar")
    flags = []
    replies = [turn(call("calendar", when="today")), "You are free."]

    def invoke(messages, **options):
        flags.append(options["personal"])
        reply = replies.pop(0)
        return AIMessage(content=reply) if isinstance(reply, str) else reply
    with patch.object(agent.models, "invoke", side_effect=invoke), patch.object(calendar_feed, "answer", return_value="You have nothing today."):
        pursue("how should I use my free time this afternoon")
        replies.append("Sure.")
        pursue("and what would you suggest after that")
    assert flags == [False, True, True], "the conversation still holds the calendar answer"


def test_adapter_translates_tool_calls_and_signatures(monkeypatch):
    client = backup_model.BackupClient(backup_model.Backup("k", "gemini-x", backup_model.PROVIDERS["gemini"][0]))
    tool = SimpleNamespace(id="b1", function=SimpleNamespace(name="weather", arguments='{"city": "Pune"}'),
                           model_extra={"extra_content": {"google": {"thought_signature": "sig"}}})
    client.client = MagicMock()
    client.client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tool]))])
    reply = client.invoke([HumanMessage("hi")])
    assert reply.tool_calls[0]["args"] == {"city": "Pune"} and reply.content == ""
    client.invoke([HumanMessage("hi"), turn(call("news", "g1")), reply])
    sent = client.client.chat.completions.create.call_args.kwargs["messages"]
    assert sent[1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "skip_thought_signature_validator"
    assert sent[2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig"


def test_openrouter_is_given_fallback_models(backup):
    client = backup_model.BackupClient(backup_model.Backup("k", "a:free, b:free", backup.address))
    client.client = MagicMock()
    client.client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi", tool_calls=None))])
    client.invoke([HumanMessage("hi")])
    sent = client.client.chat.completions.create.call_args.kwargs
    assert sent["model"] == "a:free" and sent["extra_body"] == {"models": ["a:free", "b:free"]}


def test_leftover_web_marks_do_not_reach_a_saved_document(tmp_path):
    import docx
    with patch("config.paths.known_folder", return_value=str(tmp_path)):
        skills.save_document("Notes", "# Deadlocks\n---\n> **Key**: break one\n| A | B |\n|---|---|\n| one<br>two | x |")
    document = docx.Document(str(tmp_path / "SentinAL" / "Notes.docx"))
    assert [item.text for item in document.paragraphs] == ["Notes", "Deadlocks", "Key: break one"]
    assert document.tables[0].rows[1].cells[0].text == "one\ntwo"


# ── Day planning ─────────────────────────────────────────────────────────────

def test_plan_keeps_every_rule_and_finishes_as_early_as_possible():
    text = day_plan.plan("Maths | 2h | \nLunch | 30 | at 13:00\nEssay | 90 | after Maths\nGym | 1h | before 12:00; not before 10:00\nCall | 15", "9:00")
    tasks = day_plan.parse("Maths | 2h | \nLunch | 30 | at 13:00\nEssay | 90 | after Maths\nGym | 1h | before 12:00; not before 10:00\nCall | 15")
    placed, complete = day_plan.solve(tasks, 540)
    assert complete and "ERROR" not in text
    spans = sorted(placed.values())
    assert all(first[1] <= second[0] for first, second in zip(spans, spans[1:], strict=False))
    assert placed["lunch"] == (780, 810) and placed["gym"][0] >= 600 and placed["gym"][1] <= 720
    assert placed["essay"][0] >= placed["maths"][1]
    # Maths and gym must both end by 13:00, so the essay can only start after lunch.
    assert spans[-1][1] == 900


def test_order_changes_only_when_it_helps():
    assert "Everything is finished at 11:00 AM" in day_plan.plan("A | 60\nB | 60", "9:00")
    plan = day_plan.plan("Long | 120\nShort | 60\nMeeting | 30 | at 10:00", "9:00")
    assert plan.startswith("9:00 AM to 10:00 AM: Short") and "finished at 12:30 PM" in plan


@pytest.mark.parametrize(("tasks", "finish", "expected"), [
    ("A | 120\nB | 90", "12:00", "IMPOSSIBLE"), ("A | 60 | at 9:00\nB | 60 | at 9:30", "", "overlap"),
    ("A | soon", "", "not a length"), ("A | 60 | after Z", "", "not another task"), ("A | 60 | whenever", "", "unknown"),
    ("A | 60 | after B\nB | 60 | after A", "", "IMPOSSIBLE"), ("", "", "between 1 and 14"),
])
def test_impossible_or_unclear_plans_are_reported(tasks, finish, expected):
    assert expected in day_plan.plan(tasks, "9:00", finish)


@pytest.mark.parametrize(("text", "minutes"), [("9", 540), ("2:30 pm", 870), ("12 am", 0), ("12 pm", 720), ("noon", 720), ("23:15", 1395)])
def test_clock(text, minutes):
    assert day_plan.clock(text) == minutes


# ── Long-running goals ───────────────────────────────────────────────────────

def days(count):
    return (datetime.now() + timedelta(days=count)).strftime("%Y-%m-%d")


def plan_text(*steps):
    return "\n".join(f"{days(ahead)}{' 09:00' if ahead else ''} | {who} | {what}" for ahead, who, what in steps)


def started(*steps, title="Pass the OS exam"):
    assert "started" in goals.start(goals.prepare(title, "", plan_text(*steps), "help me pass"))
    return goals.active()[-1]


def later(count, hour=12):
    moment = (datetime.now() + timedelta(days=count)).replace(hour=hour, minute=0)
    return max(moment, datetime.now() + timedelta(minutes=1))  # today's steps are due from now on


def test_a_goal_is_saved_only_after_the_user_approves_the_plan():
    steps = plan_text((1, "jarvis", "Write notes on paging"), (2, "user", "Revise the notes"))
    request = "help me get ready for my OS exam by the weekend"
    with script(turn(call("start_goal", title="OS exam", deadline=days(3), steps=steps)), "We're set.", FINE):
        first = pursue(request)
        assert first["execution"] == "PendingConfirmation" and not goals.active()
        assert "I will: Write notes on paging" in first["response"] and "you: Revise the notes" in first["response"]
        done = asyncio.run(process_command(request, confirm_token=first["confirm_token"]))
    assert done["response"] == "We're set." and [step["who"] for step in goals.active()[0]["steps"]] == ["jarvis", "user"]


@pytest.mark.parametrize(("steps", "problem"), [
    ("2020-01-01 | user | read", "already passed"), (f"{datetime.now():%Y-%m-%d} 00:00 | user | read", "a later time"), ("tomorrow | user | read", "YYYY-MM-DD"), ("", "between 1 and")])
def test_an_unusable_plan_goes_back_to_the_model(steps, problem):
    with pytest.raises(ValueError, match=problem):
        goals.prepare("Exam", "", steps)


def unattended(reply, **extra):
    async def work(goal, step):
        return {"execution": "Success", "response": reply, "agent": {"personal": False}, **extra}
    return patch.object(agent, "work_unattended", side_effect=work)


def test_due_steps_run_by_themselves_and_are_reported():
    goals._runs.clear()
    started((1, "jarvis", "Write notes on paging"), (2, "user", "Revise the notes"))
    with unattended("I wrote the notes.") as work:
        assert asyncio.run(goals.tick(datetime.now())) == [] and not work.called, "nothing is due yet"
        messages = asyncio.run(goals.tick(later(1)))
        assert asyncio.run(goals.tick(later(1, 13))) == [] and work.call_count == 1
    assert "finished a step" in messages[0]["message"] and "I wrote the notes." in messages[0]["message"]
    assert "1 of 2 steps done" in goals.report()


def test_a_step_that_needs_the_user_is_handed_over():
    goals._runs.clear()
    started((0, "jarvis", "Submit the form"))
    with unattended("NEEDS YOU: only you can sign in."):
        messages = asyncio.run(goals.tick(later(0, 23)))
    assert "need your help" in messages[0]["message"] and goals.active()[0]["steps"][0]["who"] == "user"


def test_a_stopped_goal_is_not_revived_by_work_that_finishes_late():
    goals._runs.clear()
    goal = started((0, "jarvis", "Write notes"))

    async def stop_meanwhile(*_):
        goals.stop(goal["title"])
        return {"execution": "Success", "response": "Done.", "agent": {}}
    with patch.object(agent, "work_unattended", side_effect=stop_meanwhile):
        assert asyncio.run(goals.tick(later(0, 23))) == []
    assert goals.load()[0]["status"] == "stopped"


def test_unattended_work_cannot_act():
    goal = {"title": "G", "deadline": days(1), "steps": [{"id": "s", "what": "Delete old files", "status": "todo", "note": ""}]}
    model = script(turn(call("do", command="delete notes.txt"), call("open_page", "c2", url="https://a.example")), "NEEDS YOU: I can't delete files.")
    with model, patch("capabilities.system.api_wrapper.process_command") as run:
        result = asyncio.run(agent.work_unattended(goal, goal["steps"][0]))
    assert not run.called and result["response"].startswith("NEEDS YOU")
    assert "who is away" in model.sent[1][-1].content


def test_unattended_tools_exclude_actions():
    offered = names(agent._tools_for(agent.Run(goal="research paging in an app by friday", unattended=True)))
    assert offered & agent.ACTIONS == {"save_document"} and "read_screen" not in offered


def test_the_user_is_reminded_once_then_checked_on_once():
    started((0, "user", "Revise chapter 3"))
    now = later(0, 12)
    assert "it's time to" in goals.follow_up(now)[0] and goals.follow_up(now) == []
    assert "Did you get to this" in goals.follow_up(later(1))[0]
    assert not goals.follow_up(later(1, 14))


def test_progress_works_without_a_model():
    started((1, "user", "Revise chapter 3 of the book"), (2, "user", "Solve two old papers"))
    assert skills.parse("I finished chapter 3")["action"] == "goal_done"
    assert "Next for" in skills.run("goal_done", "chapter 3")
    assert skills.parse("how are my goals going")["action"] == "goals"
    assert skills.parse("I finished my lunch") is None and skills.parse("stop working on the car") is None
    assert "complete" in skills.run("goal_done", "old papers") and not goals.active()


def test_revising_keeps_what_is_done():
    goal = started((1, "user", "Read"), (2, "user", "Practise"))
    goals.finish_step("read")
    goals.apply_revision(goals.revise(goal["id"], plan_text((3, "user", "Mock test"))))
    assert [step["what"] for step in goals.active()[0]["steps"]] == ["Read", "Mock test"]


# ── Suggestions ──────────────────────────────────────────────────────────────

NOON = datetime(2030, 5, 6, 12, 0)


def thinking(**answer):
    base = {"worth_it": True, "message": "Your report has no results section. Shall I draft one?", "request": "Draft a results section",
            "because": "Project report due Friday"}
    return script(json.dumps({**base, **answer}))


@pytest.fixture
def here(monkeypatch):
    monkeypatch.setattr(initiative, "_user_is_here", lambda: True)
    profile.update(facts=["my project report is due friday"])


def test_a_suggestion_is_offered_and_yes_carries_it_out(here):
    with thinking():
        offer = asyncio.run(initiative.consider(NOON))
    assert offer["message"].endswith("Shall I draft one?")
    dialogue.record("(You told the user this without being asked.)", offer["message"], proposal=offer["request"])
    model = script("Drafted.")
    with model:
        output = pursue("yes please")
    assert output["response"] == "Drafted." and model.sent[0][-1].content.startswith("Draft a results section")


def test_no_leaves_it():
    dialogue.record("(unasked)", "Shall I?", proposal="Do something")
    with script() as model:
        assert "leave it" in pursue("not now")["response"]
    assert not model.called


def test_accepting_a_suggestion_does_not_approve_risky_actions(tmp_path):
    dialogue.record("(unasked)", "Shall I?", proposal="Set the PC up")
    with script(turn(call("do", command="lock the pc"))):
        assert pursue("yes")["execution"] == "PendingConfirmation"


@pytest.mark.parametrize("answer", [{"worth_it": False}, {"because": "a dentist appointment on Monday"}, {"request": ""}])
def test_ungrounded_or_empty_ideas_are_dropped(here, answer):
    with thinking(**answer):
        assert asyncio.run(initiative.consider(NOON)) is None


def test_suggestions_are_rare_and_can_be_turned_off(here):
    with thinking():
        assert asyncio.run(initiative.consider(NOON))
    with script() as model:  # any request to the model would fail
        assert asyncio.run(initiative.consider(NOON + timedelta(hours=1))) is None
        assert asyncio.run(initiative.consider(NOON + timedelta(hours=4))) is None, "nothing has changed since"
        profile.update(facts=["something new"])
        assert asyncio.run(initiative.consider(NOON + timedelta(hours=11))) is None, "it is late"
        skills.run("suggestions", "off")
        assert asyncio.run(initiative.consider(NOON + timedelta(days=1))) is None
    assert not model.called


# ── Working inside apps ──────────────────────────────────────────────────────

def control(name, kind="Button"):
    return SimpleNamespace(element_info=SimpleNamespace(name=name, control_type=kind))


@pytest.fixture
def window(monkeypatch):
    monkeypatch.setattr(app_control, "_controls", {
        "C1": (7, "notepad", control("Bold"), "Button", "Bold"), "C2": (7, "notepad", control("Don't save"), "Button", "Don't save"),
        "C3": (7, "notepad", control(""), "Button", ""), "C4": (8, "discord", control("Message", "Edit"), "Edit", "Message")})
    monkeypatch.setattr(app_control, "_granted", {})
    monkeypatch.setattr(app_control, "_act", lambda *arguments: "Done.")


@pytest.mark.parametrize(("key", "how", "text", "expected"), [
    ("C1", "click", "", False), ("C2", "click", "", True), ("C3", "click", "", True), ("C4", "type", "hello", False),
    ("C4", "type", "hello\n", True), ("C4", "press", "enter", True), ("C1", "press", "ctrl+s", False)])
def test_buttons_with_consequences_need_their_own_approval(window, key, how, text, expected):
    assert app_control.risky(key, how, text) is expected


def test_the_users_own_text_is_not_changed_without_asking(window, monkeypatch):
    app_control._controls["C5"] = (7, "notepad", control("Text editor", "Document"), "Document", "Text editor")
    monkeypatch.setattr(app_control, "_typed", {})
    monkeypatch.setattr(app_control, "_content", lambda _: "my diary")
    assert app_control.risky("C5", "type", "hello") and app_control.risky("C5", "replace", "hello")
    app_control._typed[7] = "my diary"
    assert not app_control.risky("C5", "type", "hello"), "text the assistant wrote may be continued"
    monkeypatch.setattr(app_control, "_typed", {})
    monkeypatch.setattr(app_control, "_content", lambda _: "")
    assert not app_control.risky("C5", "type", "hello")


@pytest.mark.parametrize(("title", "secret"), [
    (".env - Notepad", True), ("*.env - Notepad", True), ("passwords.txt - Notepad", True), ("server.pem", True), ("notes on the environment.txt", False), ("report.docx", False)])
def test_windows_showing_secret_files_are_not_read(title, secret):
    assert bool(app_control._SECRET_FILE.search(title)) is secret
    if secret:
        with patch("win32gui.GetWindowText", return_value=title):
            assert "holds secrets" in app_control._look(7, "notepad")


def test_several_clicks_go_in_one_step_but_not_past_a_risky_one(window):
    app_control._granted[7] = float("inf")
    assert app_control.act("C1, C1", "click") == "Done."
    assert app_control.risky("C1, C2", "click", "") and "approval" in app_control.act("C1, C2", "click")


def test_ongoing_help_becomes_a_goal_even_if_the_model_only_writes_a_document():
    with script("Here is some advice.", turn(call("start_goal", title="OS exam", deadline=days(3), steps=plan_text((1, "user", "Revise"))))):
        output = pursue("help me get ready for the exam and keep working on it with me")
    assert output["execution"] == "PendingConfirmation" and "Take on the goal" in output["response"]


def test_only_one_question_is_asked_before_the_goal_is_planned():
    goal = turn(call("start_goal", title="OS exam", deadline=days(3), steps=plan_text((1, "user", "Revise"))))
    with script("Which topics?", "And at what time?", goal) as _:
        assert pursue("help me get ready for the exam and keep working on it with me")["response"] == "Which topics?"
        assert "Take on the goal" in pursue("paging and deadlocks, please set it up")["response"]


@pytest.mark.parametrize(("text", "expected"), [
    ("help me get ready for my exam by friday", True), ("keep me on track with my thesis", True), ("help me choose a phone for 20000", False),
    ("what should I do before lunch", False), ("write a plan for my exam", False)])
def test_requests_for_ongoing_help(text, expected):
    assert bool(agent._ONGOING.search(text)) is expected


def test_an_email_is_prepared_only_once():
    draft = dict(to="", subject="Leave", body="Dear Sir")
    with script(turn(call("draft_email", **draft)), turn(call("draft_email", "c2", **draft)), "Ready.", FINE), \
            patch.object(drafts.webbrowser, "open", return_value=True) as browser:
        pursue("write an email to my teacher about leave")
    assert browser.call_count == 1


def test_nothing_in_an_app_works_without_approval(window):
    assert "approval for that app has ended" in app_control.act("C1", "click")
    app_control._granted[7] = float("inf")
    assert app_control.act("C1", "click") == "Done."
    assert "needs the user's approval" in app_control.act("C2", "click") and app_control.act("C2", "click", approved=True) == "Done."
    assert "out of date" in app_control.act("C99", "click")


@pytest.mark.parametrize(("title", "process"), [("Admin", "powershell.exe"), ("Bank - Chrome", "chrome.exe"), ("Settings", "applicationframehost.exe")])
def test_sensitive_programs_are_never_controlled(title, process):
    with patch("capabilities.personal.awareness.user_windows", return_value=[(1, title, process)]):
        assert "for safety" in app_control.check(title)


def test_the_agent_asks_before_entering_an_app(monkeypatch):
    monkeypatch.setenv("SENTINAL_AGENT_SHARE_PRIVATE", "screen")
    request = "in notepad type a short welcome note"
    with script(turn(call("use_app", app="notepad")), "Done.", FINE) as _, patch.object(app_control, "check", return_value=None), \
            patch.object(app_control, "use", return_value="Window: notes\nC1 Document 'Text editor'") as use:
        first = pursue(request)
        assert first["execution"] == "PendingConfirmation" and "Work inside" in first["response"] and not use.called
        done = asyncio.run(process_command(request, confirm_token=first["confirm_token"]))
    assert use.called and done["response"] == "Done." and done["agent"]["personal"]


# ── Email and events ─────────────────────────────────────────────────────────

def opened(browser):
    return {key: value[0] for key, value in parse_qs(urlparse(browser.call_args.args[0]).query).items()}


def test_an_email_is_filled_in_but_not_sent_and_the_address_stays_here():
    model = script(turn(call("draft_email", to="{{P1}}", subject="Leave", body="Dear Sir,\nI am unwell.")), "It's ready to send.", FINE)
    with model, patch.object(drafts.webbrowser, "open", return_value=True) as browser:
        output = pursue("write an email to prof.rao@college.edu saying I am unwell")
        assert output["execution"] == "Success"
        assert opened(browser)["to"] == "prof.rao@college.edu" and opened(browser)["body"].startswith("Dear Sir")
        model.left.append("Glad to help.")
        pursue("what should I do about the missed classes")
    assert len(model.sent) == 3 and "prof.rao" not in str(model.sent), "nor in a later request"


def test_an_invented_address_is_refused():
    with script(turn(call("draft_email", to="someone@made.up", subject="Hi", body="Hello")), "Who should it go to?"), \
            patch.object(drafts.webbrowser, "open") as browser:
        pursue("write an email to my professor about leave")
    assert not browser.called


def test_an_event_reports_a_clash_and_leaves_saving_to_the_user():
    day = datetime.now() + timedelta(days=2)
    busy = calendar_feed.Event(day.replace(hour=14, minute=0).astimezone(), day.replace(hour=16, minute=0).astimezone(), "Lab")
    with patch.object(drafts.webbrowser, "open", return_value=True) as browser, patch.object(calendar_feed, "configured", return_value=True), \
            patch.object(calendar_feed, "events", return_value=[busy]):
        text = drafts.calendar_event("Review", f"{day:%Y-%m-%d}", "3 pm")
    assert "overlaps with Lab" in text and "not saved yet" in text
    assert opened(browser)["dates"] == f"{day:%Y%m%d}T150000/{day:%Y%m%d}T160000"
    assert drafts.calendar_event("Review", "2020-01-01", "3 pm").startswith("ERROR")


def test_a_reply_is_saved_as_a_draft_in_its_thread(monkeypatch):
    monkeypatch.setenv("SENTINAL_EMAIL_ADDRESS", "me@gmail.com")
    monkeypatch.setenv("SENTINAL_EMAIL_APP_PASSWORD", "abcd efgh")
    imap = MagicMock()
    imap.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\Drafts \\HasNoChildren) "/" "[Gmail]/Drafts"'])
    imap.append.return_value = ("OK", [])
    with patch.object(drafts.imaplib, "IMAP4_SSL", return_value=imap):
        text = drafts.draft_email("rao@x.edu", "Re: Lab\r\nBcc: evil@x.com", "Thanks", {"id": "<1@x>", "references": ""})
    folder, flags, _, raw = imap.append.call_args.args
    assert folder == '"[Gmail]/Drafts"' and "Draft" in flags and b"In-Reply-To: <1@x>" in raw and b"\nBcc:" not in raw
    assert "has not been sent" in text


def test_reading_mail_leaves_it_unread(monkeypatch):
    monkeypatch.setenv("SENTINAL_EMAIL_ADDRESS", "me@gmail.com")
    monkeypatch.setenv("SENTINAL_EMAIL_APP_PASSWORD", "abcd")
    imap = MagicMock()
    raw = b"From: Rao <rao@x.edu>\r\nSubject: Lab\r\nMessage-ID: <1@x>\r\nContent-Type: text/html\r\n\r\n<style>x{}</style><p>Submit by Friday</p>"
    imap.uid.side_effect = [("OK", [b"4 9"]), ("OK", [(b"9", raw)]), ("OK", [(b"4", raw)])]
    with patch.object(drafts.imaplib, "IMAP4_SSL", return_value=imap):
        mails = drafts.read_mail("unread")
    assert mails[0]["address"] == "rao@x.edu" and mails[0]["text"] == "Submit by Friday"
    assert imap.select.call_args.kwargs == {"readonly": True} and "PEEK" in imap.uid.call_args_list[1].args[2]


def test_email_text_stays_on_this_pc_unless_shared():
    run, mail = agent.Run(goal="any new mail"), {"from": "Rao", "address": "r@x.edu", "date": "", "subject": "Marks", "text": "You got 91"}
    with patch.object(drafts, "read_mail", return_value=[mail]), patch("capabilities.personal.awareness._ask_local", return_value="Rao sent your marks."):
        text = agent._read_email(run, "unread", "what is new")
    assert "91" not in text and "{{P1}}" in text and "Rao sent your marks." in run.fill("{{P1}}")


@pytest.mark.parametrize(("text", "tool", "expected"), [
    ("write an email to my teacher", "draft_email", True), ("add my exam to my calendar on friday at 9", "book_event", True),
    ("help me prepare for the exam", "start_goal", True), ("why is the sky blue", "start_goal", False), ("why is the sky blue", "app_act", False)])
def test_tools_are_offered_when_they_could_help(text, tool, expected):
    assert (tool in names(agent._tools_for(agent.Run(goal=text)))) is expected


@pytest.mark.parametrize(("text", "expected"), [
    ("write an email to prof@college.edu about leave", True), ("add a meeting with Ravi to my calendar on friday at 3", True),
    ("open calculator and work out 12 times 9 in the app", True), ("open notepad", False), ("remind me to call Ravi at 5 pm", False)])
def test_new_kinds_of_request_reach_the_agent(text, expected):
    assert agent.wants(text) is expected
