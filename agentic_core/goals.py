"""Goals that take days: a dated plan, worked on in the background and followed up.

A goal is created only when the user asks for one and approves its plan. Each step belongs
either to the assistant or to the user. The assistant's steps run by themselves when they are
due, but unattended work can only read, research and save new documents: anything else is left
for the user. Everything is kept in one local file."""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta

MAX_ACTIVE = 6
MAX_STEPS = 16
DAILY_RUNS = 6          # unattended steps a day, so the user's own requests keep most of the free quota
RETRY_SECONDS = 3 * 3600
_lock = threading.RLock()


def _path() -> str:
    from config.paths import DATA_DIR
    return os.path.join(DATA_DIR, "goals.json")


def load() -> list[dict]:
    with _lock:
        try:
            with open(_path(), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return []
        return data if isinstance(data, list) else []


def _save(goals: list[dict]) -> None:
    temporary = _path() + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(goals, handle, ensure_ascii=False, indent=1)
    os.replace(temporary, _path())


def _change(goal_id: str, edit) -> dict | None:
    """Apply edit(goal) to the saved goal, so work finishing late cannot undo a newer change."""
    with _lock:
        goals = load()
        goal = next((item for item in goals if item["id"] == goal_id), None)
        if goal:
            edit(goal)
            _save(goals)
        return goal


def active() -> list[dict]:
    return [goal for goal in load() if goal["status"] == "active"]


def _now() -> datetime:
    return datetime.now()  # noqa: DTZ005 (the user's clock)


# ── The plan ─────────────────────────────────────────────────────────────────

def parse_steps(text: str, now: datetime | None = None) -> list[dict]:
    """Lines of: YYYY-MM-DD [HH:MM] | jarvis or user | what."""
    from agentic_core.day_plan import clock
    now, steps = now or _now(), []
    for line in text.replace("\\n", "\n").splitlines():
        parts = [part.strip() for part in line.strip(" -*").split("|", 2)]
        if parts == [""]:
            continue
        when = re.fullmatch(r"(\d{4}-\d\d-\d\d)(?:[ T]+(.+))?", parts[0])
        if len(parts) != 3 or not when or not parts[2]:
            raise ValueError(f"write '{line.strip()[:80]}' as: YYYY-MM-DD HH:MM | jarvis or user | what")
        who = {"me": "user", "you": "user", "user": "user"}.get(parts[1].lower(), "jarvis")
        day = datetime.fromisoformat(when[1])
        moment = day + timedelta(minutes=clock(when[2]) if when[2] else 9 * 60)
        if not when[2] and moment.date() == now.date():
            moment = max(moment, now)
        if moment < now - timedelta(minutes=5):
            raise ValueError(f"{parts[0]} has already passed; it is now {now:%Y-%m-%d %H:%M}, so give '{parts[2][:50]}' a later time")
        steps.append({"id": uuid.uuid4().hex[:6], "what": parts[2][:300], "who": who, "due": moment.isoformat(timespec="minutes"),
                      "status": "todo", "note": ""})
    if not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError(f"give between 1 and {MAX_STEPS} steps")
    return sorted(steps, key=lambda step: step["due"])


def prepare(title: str, deadline: str, steps: str, asked: str = "") -> dict:
    """A checked plan, not yet saved. Raises ValueError with what to correct."""
    title = re.sub(r"\s+", " ", title).strip()[:120]
    if not title:
        raise ValueError("the goal needs a title")
    if len(active()) >= MAX_ACTIVE:
        raise ValueError("there are already six active goals; one must be finished or stopped first")
    if any(goal["title"].lower() == title.lower() for goal in active()):
        raise ValueError("that goal already exists; use revise_goal to change its plan")
    planned = parse_steps(steps)
    end = date.fromisoformat(deadline.strip()[:10]) if deadline.strip() else date.fromisoformat(planned[-1]["due"][:10])
    if date.fromisoformat(planned[-1]["due"][:10]) > end:
        raise ValueError(f"a step is planned after the deadline, {end}")
    return {"title": title, "deadline": end.isoformat(), "steps": planned, "asked": asked[:500]}


def _day(value: str, now: datetime | None = None) -> str:
    day, today = date.fromisoformat(value[:10]), (now or _now()).date()
    return {0: "today", 1: "tomorrow", -1: "yesterday"}.get((day - today).days, f"{day:%A} {day.day} {day:%B}")


def outline(plan: dict) -> str:
    lines = [f"{_day(step['due'])}, {'I will' if step['who'] == 'jarvis' else 'you'}: {step['what']}" for step in plan["steps"]]
    return f"\"{plan['title']}\", by {_day(plan['deadline'])}.\n" + "\n".join(lines)


def start(plan: dict) -> str:
    with _lock:
        if len(active()) >= MAX_ACTIVE:
            return "ERROR: There are already six active goals. Finish or stop one first."
        goal = {"id": uuid.uuid4().hex[:8], "status": "active", "created": _now().isoformat(timespec="minutes"), **plan}
        finished = [item for item in load() if item["status"] != "active"][-20:]
        _save([*finished, *active(), goal])
    mine = sum(step["who"] == "jarvis" for step in goal["steps"])
    return (f"The goal \"{goal['title']}\" is started with {len(goal['steps'])} steps, {mine} of them mine. "
            "I'll do mine when they are due, remind you of yours, and tell you how it's going.")


def find(name: str, only_active: bool = True) -> dict | None:
    from capabilities.personal.profile import _words
    goals = active() if only_active else load()
    exact = next((goal for goal in goals if goal["id"] == name.strip() or goal["title"].lower() == name.strip().lower()), None)
    if exact or not goals:
        return exact
    wanted = _words(name) - {"goal"}
    if not wanted:
        return goals[0] if len(goals) == 1 else None
    scored = sorted(((len(wanted & _words(goal["title"])), index) for index, goal in enumerate(goals)), reverse=True)
    if not scored[0][0] or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None
    return goals[scored[0][1]]


def revise(goal_id: str, steps: str) -> dict:
    """New unfinished steps, checked but not saved."""
    goal = find(goal_id)
    if not goal:
        raise ValueError("there is no such active goal")
    planned = parse_steps(steps)
    end = max(goal["deadline"], planned[-1]["due"][:10])
    return {"id": goal["id"], "title": goal["title"], "deadline": end, "steps": planned}


def apply_revision(plan: dict) -> str:
    def edit(goal):
        goal["steps"] = [step for step in goal["steps"] if step["status"] == "done"] + plan["steps"]
        goal["deadline"] = plan["deadline"]
    return f"The plan for \"{plan['title']}\" is updated." if _change(plan["id"], edit) else "ERROR: That goal no longer exists."


def match_step(text: str) -> tuple[dict, dict] | None:
    """The user's unfinished step that some words clearly refer to."""
    from capabilities.personal.profile import _words
    wanted = _words(text)
    scored = sorted(((len(wanted & _words(step["what"])) / max(1, len(wanted)), goal, step) for goal in active() for step in goal["steps"]
                     if step["status"] != "done"), key=lambda item: -item[0])
    if not scored or scored[0][0] < 0.6 or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None
    return scored[0][1], scored[0][2]


def finish_step(text: str) -> str:
    found = match_step(text)
    if not found:
        return "ERROR: I couldn't tell which step that is. Ask me how your goals are going, and I'll read them out."
    goal = _set_step(found[0]["id"], found[1]["id"], status="done")
    left = [step for step in goal["steps"] if step["status"] != "done"]
    if not left:
        _change(goal["id"], lambda item: item.update(status="done"))
        return f"Marked as done. That was the last step, so your goal \"{goal['title']}\" is complete. Well done."
    return f"Marked as done. Next for \"{goal['title']}\": {left[0]['what']}, {_day(left[0]['due'])}."


def _set_step(goal_id: str, step_id: str, **values) -> dict | None:
    def edit(goal):
        for step in goal["steps"]:
            if step["id"] == step_id:
                step.update(values)
    return _change(goal_id, edit)


def stop(name: str) -> str:
    goal = find(name)
    if not goal:
        return "ERROR: I couldn't tell which goal you mean. Your goals: " + ("; ".join(item["title"] for item in active()) or "none") + "."
    _change(goal["id"], lambda item: item.update(status="stopped"))
    return f"I've stopped working on \"{goal['title']}\"."


def report() -> str:
    goals = active()
    if not goals:
        return "You have no goals in progress. Tell me something you want to achieve and by when, and I'll plan it and work on it with you."
    parts = []
    for goal in goals:
        done = sum(step["status"] == "done" for step in goal["steps"])
        left = [step for step in goal["steps"] if step["status"] != "done"]
        text = f"{goal['title']}, due {_day(goal['deadline'])}: {done} of {len(goal['steps'])} steps done"
        if left:
            text += f". Next, {'I' if left[0]['who'] == 'jarvis' else 'you'}: {left[0]['what']}, {_day(left[0]['due'])}"
        parts.append(text)
    return ("Your goal is " if len(parts) == 1 else f"You have {len(parts)} goals. ") + ". ".join(parts) + "."


def card_blocks() -> list[dict]:
    """The active goals as timelines for the screen."""
    shown = []
    for goal in active():
        done = sum(step["status"] == "done" for step in goal["steps"])
        shown.append({"kind": "timeline", "title": goal["title"], "done": done, "due": _day(goal["deadline"]), "items": [
            {"what": step["what"], "who": step["who"], "when": _when(step["due"]), "done": step["status"] == "done",
             "late": _late(step)} for step in goal["steps"]]})
    return shown


def _late(step: dict) -> bool:
    """Unfinished well after its time; a few hours are allowed, since a step rarely ends on the minute."""
    return step["status"] != "done" and datetime.fromisoformat(step["due"]) < _now() - timedelta(hours=3)


def _when(due: str) -> str:
    from agentic_core.day_plan import show
    moment = datetime.fromisoformat(due)
    return f"{_day(due)[:1].upper()}{_day(due)[1:]}, {show(moment.hour * 60 + moment.minute)}"


def card_actions() -> list[dict]:
    """A button for the user's next step of each goal, and one to change the plan."""
    buttons = []
    for goal in active()[:2]:
        mine = next((step for step in goal["steps"] if step["who"] == "user" and step["status"] != "done"), None)
        if mine:
            buttons.append({"label": f"Done: {mine['what'][:38]}{'…' if len(mine['what']) > 38 else ''}", "say": f"I've finished {mine['what']}"})
        if any(_late(step) for step in goal["steps"]):
            buttons.append({"label": "Replan what's late", "say": f"Replan my goal {goal['title']}: move the unfinished steps to later times"})
    return buttons


def details() -> str:
    """Every goal with its steps, for the reasoning model."""
    return "\n".join(
        f"Goal {goal['id']} \"{goal['title']}\", deadline {goal['deadline']}\n" + "\n".join(
            f"- {step['due']} | {step['who']} | {step['what']} | {step['status']}" + (f" | {step['note'][:200]}" if step["note"] else "")
            for step in goal["steps"]) for goal in active()) or "The user has no goals in progress."


def holds_private() -> bool:
    return any(step.get("private") for goal in active() for step in goal["steps"])


# ── Background work ──────────────────────────────────────────────────────────

_runs: list[float] = []


def due_step(now: datetime) -> tuple[dict, dict] | None:
    """The assistant's earliest step that is due and not waiting for another try."""
    ready = [(step["due"], goal, step) for goal in active() for step in goal["steps"]
             if step["who"] == "jarvis" and step["status"] == "todo" and step["due"] <= now.isoformat(timespec="minutes")
             and step.get("retry_at", 0) <= now.timestamp()]
    return min(ready, key=lambda item: item[0])[1:] if ready else None


async def work(now: datetime) -> dict | None:
    """Carry out one due step. Returns what to tell the user, or None."""
    from agentic_core import agent
    found = due_step(now)
    _runs[:] = [stamp for stamp in _runs if time.time() - stamp < 86400]
    if not found or len(_runs) >= DAILY_RUNS or not agent.models.available():
        return None
    goal, step = found
    _runs.append(time.time())
    print(f"[Goals] Working on: {step['what'][:80]}")
    result = await agent.work_unattended(goal, step)
    current = next((item for item in active() if item["id"] == goal["id"]), None)
    if not current or not any(item["id"] == step["id"] and item["status"] == "todo" for item in current["steps"]):
        return None  # stopped, finished or replanned while this ran
    private = bool(result and result["agent"].get("personal"))
    if result and result["execution"] == "Success" and not result["response"].startswith("NEEDS YOU"):
        goal = _set_step(goal["id"], step["id"], status="done", note=result["response"][:900], private=private)
        text = f"I've finished a step of your goal \"{goal['title']}\": {step['what']}. {_brief(result['response'])}"
        if all(item["status"] == "done" for item in goal["steps"]):
            _change(goal["id"], lambda item: item.update(status="done"))
            text += " That was the last step, so the goal is complete."
        return {"message": text, "private": private}
    if result and result["response"].startswith("NEEDS YOU"):
        reason = result["response"].removeprefix("NEEDS YOU").lstrip(": ")
        _set_step(goal["id"], step["id"], who="user", status="todo", asked=True, note=reason[:900], private=private)
        return {"message": f"For your goal \"{goal['title']}\", I need your help with this step: {step['what']}. {_brief(reason)}", "private": private}
    tries = step.get("tries", 0) + 1
    _set_step(goal["id"], step["id"], tries=tries, retry_at=now.timestamp() + RETRY_SECONDS)
    if tries < 3:
        return None
    _set_step(goal["id"], step["id"], who="user", asked=True, note="I tried three times and could not finish this.")
    return {"message": f"I couldn't finish a step of your goal \"{goal['title']}\" after three tries: {step['what']}. It's now on your list.", "private": False}


def _brief(text: str) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(sentences[:2])[:260]


def follow_up(now: datetime) -> list[str]:
    """Reminders of the user's own steps, one check on each late one, and passed deadlines."""
    messages = []
    for goal in active():
        for step in goal["steps"]:
            if step["who"] != "user" or step["status"] != "todo":
                continue
            late = date.fromisoformat(step["due"][:10]) < now.date()
            if not step.get("asked") and step["due"] <= now.isoformat(timespec="minutes") and not late:
                _set_step(goal["id"], step["id"], asked=True)
                messages.append(f"For your goal \"{goal['title']}\", it's time to: {step['what']}. Tell me when you've finished it.")
            elif late and not step.get("chased") and 8 <= now.hour < 22:
                _set_step(goal["id"], step["id"], asked=True, chased=True)
                messages.append(f"Did you get to this for \"{goal['title']}\"? {step['what']}, planned for {_day(step['due'], now)}. "
                                "Tell me if it's done, or ask me to replan the goal.")
        if date.fromisoformat(goal["deadline"]) < now.date():
            _change(goal["id"], lambda item: item.update(status="ended"))
            left = [step["what"] for step in goal["steps"] if step["status"] != "done"]
            messages.append(f"The deadline for \"{goal['title']}\" has passed with {len(goal['steps']) - len(left)} of {len(goal['steps'])} "
                            f"steps done." + (f" Not finished: {'; '.join(left[:3])}." if left else ""))
    return messages


async def tick(now: datetime | None = None) -> list[dict]:
    now = now or _now()
    messages = [{"message": text, "private": False} for text in await asyncio.to_thread(follow_up, now)]
    done = await work(now)
    return messages + ([done] if done else [])
