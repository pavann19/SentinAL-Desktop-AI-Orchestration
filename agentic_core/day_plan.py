"""Exact day planning: the model says what must be done, this works out when.

Language models add clock times unreliably, so they only describe the tasks and their rules."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from itertools import pairwise

DAY = 24 * 60


class PlanError(ValueError):
    """Its message tells the model what to correct."""


@dataclass
class Task:
    name: str
    minutes: int
    at: int | None = None
    earliest: int = 0
    latest_end: int | None = None
    after: list[str] = field(default_factory=list)


def clock(text: str) -> int:
    """Minutes after midnight for 14:30, 2:30 pm, 9am, noon or midnight."""
    value = text.strip().lower().replace(".", "")
    if value in {"noon", "midday"}:
        return 12 * 60
    if value == "midnight":
        return DAY
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", value)
    if not match:
        raise PlanError(f"'{text}' is not a time. Use for example 14:30 or 2:30 pm")
    hour, minute, half = int(match[1]), int(match[2] or 0), match[3]
    if minute > 59 or hour > (12 if half else 24) or (half and hour == 0):
        raise PlanError(f"'{text}' is not a time")
    if half:
        hour = hour % 12 + (12 if half == "pm" else 0)
    return hour * 60 + minute


def show(minutes: int) -> str:
    hour, minute = divmod(minutes % DAY, 60)
    return f"{hour % 12 or 12}:{minute:02d} {'PM' if hour >= 12 else 'AM'}" + (" the next day" if minutes > DAY else "")


def length(text: str) -> int:
    value = text.strip().lower()
    if re.fullmatch(r"\d+", value):
        minutes = float(value)
    else:
        match = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*m(?:in(?:ute)?s?)?)?", value)
        if not match or not any(match.groups()):
            raise PlanError(f"'{text}' is not a length. Use minutes, such as 90")
        minutes = float(match[1] or 0) * 60 + float(match[2] or 0)
    if not 0 < minutes <= DAY:
        raise PlanError(f"'{text}' is not a usable length")
    return round(minutes)


def parse(lines: str) -> list[Task]:
    tasks = []
    for line in lines.replace("\\n", "\n").splitlines():
        parts = [part.strip() for part in line.strip(" -*").split("|")]
        if not parts[0]:
            continue
        if len(parts) < 2:
            raise PlanError(f"write '{line.strip()}' as: name | minutes | rules")
        task = Task(parts[0], length(parts[1]))
        for rule in filter(None, (rule.strip() for rule in ";".join(parts[2:]).split(";"))):
            match = re.fullmatch(r"(at|not before|before|after)\s+(.+)", rule, re.IGNORECASE)
            if not match:
                raise PlanError(f"the rule '{rule}' is unknown. Use: at TIME; before TIME; not before TIME; after TASK")
            kind, value = match[1].lower(), match[2]
            if kind == "at":
                task.at = clock(value)
            elif kind == "before":
                task.latest_end = clock(value)
            elif kind == "not before":
                task.earliest = clock(value)
            else:
                task.after.append(value.lower())
        tasks.append(task)
    names = [task.name.lower() for task in tasks]
    if not tasks or len(tasks) > 14:
        raise PlanError("give between 1 and 14 tasks")
    if len(set(names)) != len(names):
        raise PlanError("give every task a different name")
    for task in tasks:
        for wanted in task.after:
            if wanted not in names or wanted == task.name.lower():
                raise PlanError(f"'{task.name}' comes after '{wanted}', which is not another task in the list")
    return tasks


def _free(start: int, minutes: int, busy: list[tuple[int, int]]) -> int:
    for begin, end in sorted(busy):
        if start + minutes <= begin:
            break
        start = max(start, end)
    return start


def solve(tasks: list[Task], start: int, finish_by: int | None = None, seconds: float = 1.0):
    """(placed as {name: (start, end)}, whether every order was tried). None when nothing fits.

    Every order is tried, each task taking the first gap where it fits, which is enough to find
    the earliest possible finish. Of equally good plans, the one closest to the given order wins."""
    fixed = {task.name.lower(): (task.at, task.at + task.minutes) for task in tasks if task.at is not None}
    for name, (begin, _) in fixed.items():
        if begin < start:
            raise PlanError(f"'{name}' is fixed before the day starts")
    spans = sorted(fixed.values())
    if any(first[1] > second[0] for first, second in pairwise(spans)):
        raise PlanError("two tasks with fixed times overlap")
    free = [task for task in tasks if task.at is None]
    best: list = [None, None]
    deadline, complete = time.monotonic() + seconds, True

    def check(placed) -> bool:
        return all((task.latest_end is None or placed[task.name.lower()][1] <= task.latest_end)
                   and placed[task.name.lower()][0] >= task.earliest
                   and all(placed[name][1] <= placed[task.name.lower()][0] for name in task.after) for task in tasks)

    def visit(left, placed):
        nonlocal complete
        if time.monotonic() > deadline:
            complete = False
            return
        finish = max((end for _, end in placed.values()), default=start)
        if best[1] is not None and finish >= best[1]:
            return
        if not left:
            if check(placed):
                best[0], best[1] = dict(placed), finish
            return
        for task in left:
            if any(name not in placed for name in task.after):
                continue
            begin = _free(max([start, task.earliest] + [placed[name][1] for name in task.after]), task.minutes, list(placed.values()))
            end = begin + task.minutes
            if end > min(limit for limit in (task.latest_end, finish_by, 2 * DAY) if limit is not None):
                continue
            visit([other for other in left if other is not task], {**placed, task.name.lower(): (begin, end)})

    if finish_by is None or all(end <= finish_by for _, end in fixed.values()):
        visit(free, fixed)
    return best[0], complete


def plan(tasks_text: str, start_text: str, finish_text: str = "") -> str:
    try:
        tasks, start = parse(tasks_text), clock(start_text)
        finish_by = clock(finish_text) if finish_text.strip() else None
        placed, complete = solve(tasks, start, finish_by)
    except PlanError as exc:
        return f"ERROR: {exc}."
    total = sum(task.minutes for task in tasks)
    if placed is None:
        room = f" The tasks need {total} minutes and there are {finish_by - start}." if finish_by is not None and total > finish_by - start else ""
        return ("IMPOSSIBLE: no order of these tasks satisfies every rule." + room if complete else
                "No plan was found in the time allowed; it may still be possible with fewer tasks.")
    names = {task.name.lower(): task.name for task in tasks}
    lines, previous = [], start
    for name, (begin, end) in sorted(placed.items(), key=lambda item: item[1]):
        if begin > previous:
            lines.append(f"{show(previous)} to {show(begin)}: free ({begin - previous} min)")
        lines.append(f"{show(begin)} to {show(end)}: {names[name]} ({end - begin} min)")
        previous = max(previous, end)
    note = "This is the earliest possible finish." if complete else "An earlier finish may be possible."
    return "\n".join(lines) + f"\nEverything is finished at {show(previous)}. {note} Copy these times exactly."
