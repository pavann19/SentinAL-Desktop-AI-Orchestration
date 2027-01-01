"""Exact answers to everyday sums, dates and conversions, worked out here without an AI request.

Each function returns None unless it is sure what was asked: every number in the request must
have been used, so "45 days from today, but only weekdays" is left for the agent."""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta

_NUM = r"\d[\d,]*(?:\.\d+)?"
_SCALE = {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "crore": 1e7, "crores": 1e7, "million": 1e6}
_MONEY = rf"(?:₹|rs\.?|inr|\$|€|£)?\s*(?P<{{0}}>{_NUM})\s*(?P<{{0}}s>k|thousand|lakhs?|lac|crores?|million)?\b"


def _value(match, name: str) -> float:
    return float(match[name].replace(",", "")) * _SCALE.get((match[name + "s"] or "").lower(), 1)


def _show(value: float, digits: int = 2) -> str:
    text = f"{value:,.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _numbers(text: str) -> int:
    return len(re.findall(_NUM, text))


def _today() -> date:
    return datetime.now().date()  # noqa: DTZ005 (the user's clock)


def _long(day: date) -> str:
    return f"{day:%A}, {day.day} {day:%B} {day.year}"


# ── Money ────────────────────────────────────────────────────────────────────

def loan(text: str) -> str | None:
    """A level monthly instalment at a yearly rate."""
    if not re.search(r"\bemi\b|monthly (?:payment|instal+ment|repayment)", text) or _numbers(text) != 3:
        return None
    rate = re.search(rf"({_NUM})\s*(?:%|percent|per cent)", text)
    term = re.search(rf"({_NUM})\s*-?\s*(year|yr|month)s?\b", text)
    if not rate or not term or re.search(r"(?:%|percent|per cent)\s*(?:a|per|each|every)?\s*(?:month|week|day|quarter)", text):
        return None
    rest = text.replace(rate[0], " ").replace(term[0], " ")
    amount = re.search(_MONEY.format("a"), rest)
    if not amount:
        return None
    principal = _value(amount, "a")
    months = float(term[1].replace(",", "")) * (1 if term[2] == "month" else 12)
    monthly = float(rate[1].replace(",", "")) / 1200
    if not principal or not months or months != int(months) or months > 600 or monthly > 0.1:
        return None
    payment = principal / months if not monthly else principal * monthly * (1 + monthly) ** months / ((1 + monthly) ** months - 1)
    return (f"Your monthly instalment is {_show(round(payment), 0)}.\n---\n- Loan: {_show(principal)}\n- Rate: {rate[1]} percent a year\n"
            f"- Payments: {int(months)}\n- Total paid: {_show(round(payment * months), 0)}\n- Interest: {_show(round(payment * months - principal), 0)}")


def shares(text: str) -> str | None:
    """Discounts, tips, splitting a bill and "what percent"."""
    match = re.fullmatch(rf"({_NUM})\s*(?:%|percent) (off|discount on|tip on|tax on|gst on)(?: of| a| an)? {_MONEY.format('a')}", text)
    if match:
        percent, amount = float(match[1].replace(",", "")), _value(match, "a")
        part, less = amount * percent / 100, match[2] in {"off", "discount on"}
        if less and percent > 100:
            return None
        kind = {"off": "You save", "discount on": "You save", "tip on": "The tip is", "tax on": "The tax is", "gst on": "The GST is"}[match[2]]
        return f"{'You pay' if less else 'The total is'} {_show(amount - part if less else amount + part)}. {kind} {_show(part)}."
    match = re.fullmatch(rf"(?:split|divide|share) (?:a bill of )?{_MONEY.format('a')}(?: rupees| dollars)? (?:between|among|by|with) (\d+)(?: people| friends| persons| of us| ways)?", text)
    if match and 1 < int(match[3]) < 1000:
        return f"Each person pays {_show(_value(match, 'a') / int(match[3]))}."
    match = re.fullmatch(rf"(?:what )?(?:percent|percentage)(?: of)? (?:is )?({_NUM}) (?:is |out )?of ({_NUM})|({_NUM}) (?:is what percent(?:age)? of|as a percent(?:age)? of) ({_NUM})", text)
    if match:
        part, whole = (float((match[a] or match[b]).replace(",", "")) for a, b in ((1, 3), (2, 4)))
        return f"{_show(part)} is {_show(part / whole * 100)} percent of {_show(whole)}." if whole else None
    match = re.fullmatch(rf"percent(?:age)? (?:change|increase|decrease|difference) from ({_NUM}) to ({_NUM})", text)
    if match:
        old, new = (float(match[i].replace(",", "")) for i in (1, 2))
        return f"That is {'an increase' if new >= old else 'a decrease'} of {_show(abs(new - old) / old * 100)} percent." if old else None
    return None


# ── Dates ────────────────────────────────────────────────────────────────────

_MONTHS = {name.lower(): index for index, name in enumerate(calendar.month_name) if name} | {
    name.lower(): index for index, name in enumerate(calendar.month_abbr) if name}
_FIXED = {"christmas": (25, 12), "new year": (1, 1), "new year's day": (1, 1), "new years": (1, 1), "independence day": (15, 8), "republic day": (26, 1),
          "valentine's day": (14, 2), "halloween": (31, 10), "gandhi jayanti": (2, 10)}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE = rf"(?:(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<m1>{_MONTH})|(?P<m2>{_MONTH}) (?P<d2>\d{{1,2}})(?:st|nd|rd|th)?),?(?: (?P<y>\d{{4}}))?"


def _date(match) -> date | None:
    """The date named; without a year, its next occurrence."""
    day, month = int(match["d1"] or match["d2"]), _MONTHS[match["m1"] or match["m2"]]
    try:
        if match["y"]:
            return date(int(match["y"]), month, day)
        return next(found for found in (date(year, month, day) for year in (_today().year, _today().year + 1)) if found >= _today())
    except ValueError:
        return None


def _shift(day: date, count: int, unit: str) -> date:
    if unit in {"day", "week"}:
        return day + timedelta(days=count * (7 if unit == "week" else 1))
    index = day.year * 12 + day.month - 1 + count * (12 if unit == "year" else 1)
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def dates(text: str) -> str | None:
    match = re.search(r"\b(\d{1,4}) (day|week|month|year)s? (from (?:today|now)|ago|before today|after today)\b", text)
    if match and _numbers(text) == 1 and len(text) < 120 and re.search(r"\b(?:what|which) (?:is the |was the )?(?:exact )?(?:date|day|weekday)|^what(?:'s| is| was) \d|^\d+ \w+ (?:from|ago)", text) \
            and not re.search(r"\b(?:except|excluding|only|business|working|weekdays|if|but)\b", text):
        try:
            day = _shift(_today(), int(match[1]) * (-1 if match[3] in {"ago", "before today"} else 1), match[2])
        except (ValueError, OverflowError):
            return None
        return f"{match[1]} {match[2]}{'s' if match[1] != '1' else ''} {match[3]} {'was' if day < _today() else 'is'} {_long(day)}."
    match = re.fullmatch(rf"(?:how many )?(?P<unit>days|weeks) (?:are (?:there |left )?|is it |left |remain(?:ing)? |to go )?(?:until|till|til|to|before) (?:the )?(?:{_DATE}|(?P<fixed>{'|'.join(map(re.escape, _FIXED))}))", text)
    if match:
        if match["fixed"]:
            number, month = _FIXED[match["fixed"]]
            day = date(_today().year, month, number)
            day = day if day >= _today() else date(_today().year + 1, month, number)
        else:
            day = _date(match)
        if not day or day < _today():
            return None
        count = (day - _today()).days
        length = f"{count} day{'s' if count != 1 else ''}"
        if match["unit"] == "weeks":
            weeks, left = divmod(count, 7)
            length = f"{weeks} week{'s' if weeks != 1 else ''}" + (f" and {left} day{'s' if left != 1 else ''}" if left else "")
        return f"It's today, {_long(day)}." if not count else f"{length[:1].upper()}{length[1:]} until {_long(day)}."
    match = re.fullmatch(rf"(?:what|which) (?:day|weekday)(?: of the week)? (?:is|was|will|does)(?: it on| on)? (?:the )?{_DATE}(?: fall on| be)?", text)
    if match:
        day = _date(match)
        return f"{day.day} {day:%B} {day.year} {'was' if day < _today() else 'is'} a {day:%A}." if day else None
    return None


# ── Units ────────────────────────────────────────────────────────────────────

_UNITS: dict[str, tuple[str, float, str]] = {}
for _kind, _rows in {
    "length": ((1000, "kilometres", "km|kms|kilometers?|kilometres?"), (1, "metres", "m|meters?|metres?"), (0.01, "centimetres", "cm|cms|centimeters?|centimetres?"),
               (0.001, "millimetres", "mm|millimeters?|millimetres?"), (1609.344, "miles", "miles?|mi"), (0.3048, "feet", "feet|foot|ft"),
               (0.0254, "inches", "inch|inches"), (0.9144, "yards", "yards?|yd")),
    "weight": ((1, "kilograms", "kg|kgs|kilos?|kilograms?"), (0.001, "grams", "g|grams?|gm|gms"), (0.45359237, "pounds", "lbs?|pounds?"),
               (0.028349523125, "ounces", "oz|ounces?"), (1000, "tonnes", "tonnes?")),
    "volume": ((1, "litres", "l|liters?|litres?"), (0.001, "millilitres", "ml|milliliters?|millilitres?"), (3.785411784, "US gallons", "gallons?")),
    "speed": ((1, "kilometres an hour", "km/h|kmph|kph"), (1.609344, "miles an hour", "mph"), (3.6, "metres a second", "m/s")),
    "time": ((1, "seconds", "seconds?|secs?"), (60, "minutes", "minutes?|mins?"), (3600, "hours", "hours?|hrs?"), (86400, "days", "days?"), (604800, "weeks", "weeks?")),
    "area": ((1, "square metres", "square meters?|square metres?|sq m"), (0.09290304, "square feet", "square feet|square foot|sq ?ft"), (4046.8564224, "acres", "acres?"),
             (10000, "hectares", "hectares?")),
}.items():
    for _factor, _name, _words in _rows:
        for _word in _words.split("|"):
            for _spelling in (_word.replace("?", ""), re.sub(r".\?", "", _word)):
                _UNITS[_spelling] = (_kind, _factor, _name)
_HEAT = {"c": "C", "celsius": "C", "f": "F", "fahrenheit": "F", "k": "K", "kelvin": "K"}


def units(text: str) -> str | None:
    match = re.fullmatch(rf"(?:convert |how (?:many|much) )?(-?{_NUM})\s*(?:degrees? |°\s*)?([a-z][a-z/ ]*?) (?:in|to|into|as) (?:degrees? |°\s*)?([a-z][a-z/ ]*)", text)
    if match:
        amount, source, target = float(match[1].replace(",", "")), match[2].strip(), match[3].strip()
    else:
        match = re.fullmatch(rf"how many ([a-z][a-z/ ]*?) (?:are |is )?(?:there )?in (?:({_NUM})|an?) ?([a-z][a-z/ ]*)", text)
        if not match:
            return None
        amount, source, target = float((match[2] or "1").replace(",", "")), match[3].strip(), match[1].strip()
    if source in _HEAT and target in _HEAT and source != target:
        kelvin = {"C": amount + 273.15, "F": (amount - 32) * 5 / 9 + 273.15, "K": amount}[_HEAT[source]]
        value = {"C": kelvin - 273.15, "F": (kelvin - 273.15) * 9 / 5 + 32, "K": kelvin}[_HEAT[target]]
        names = {"C": "degrees Celsius", "F": "degrees Fahrenheit", "K": "kelvin"}
        return f"{_show(amount)} {names[_HEAT[source]]} is {_show(value, 1)} {names[_HEAT[target]]}."
    first, second = _UNITS.get(source), _UNITS.get(target)
    if not first or not second or first[0] != second[0] or first == second:
        return None
    value = amount * first[1] / second[1]
    result = _show(value, 2 if abs(value) >= 1 else 6)
    return f"{_show(amount)} {_name(first[2], _show(amount))} is {result} {_name(second[2], result)}."


def _name(plural: str, amount: str) -> str:
    if amount != "1":
        return plural
    return plural.replace("feet", "foot").replace("inches", "inch") if re.search(r"feet|inches", plural) else re.sub(r"s\b", "", plural, count=1)


def transfer(text: str) -> str | None:
    """How long a download takes: sizes are in bytes, line speeds in bits."""
    size = re.search(rf"({_NUM})\s*(kb|mb|gb|tb)\b", text)
    speed = re.search(rf"({_NUM})\s*(kbps|mbps|gbps|mb/s)\b", text)
    if not size or not speed or _numbers(text) != 2 or not re.search(r"how long|how much time", text) or not re.search(r"download|upload|transfer|copy", text):
        return None
    if re.search(rf"{_NUM}\s*(?:Mb|MBps|MB/s)\b", text):
        return None
    rate = float(speed[1].replace(",", "")) * {"kbps": 1e3, "mbps": 1e6, "gbps": 1e9, "mb/s": 8e6}[speed[2]]
    if not rate:
        return None
    seconds = float(size[1].replace(",", "")) * {"kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12}[size[2]] * 8 / rate
    if seconds < 90:
        length = f"{max(1, round(seconds))} seconds"
    elif seconds < 5400:
        length = f"{round(seconds / 60)} minutes"
    else:
        hours, minutes = divmod(round(seconds / 60), 60)
        length = f"{hours} hour{'s' if hours != 1 else ''}" + (f" and {minutes} minutes" if minutes else "")
    return f"About {length} at full speed. Real downloads are usually a little slower."


def answer(text: str) -> str | None:
    if len(text) > 200:
        return None
    request = re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip(" ?.!")
    request = re.sub(r"^(?:(?:hey )?jarvis,? |please |can you |could you |tell me |do you know )+", "", request)
    short = re.sub(r"^(?:what's|whats|what is|calculate|how much is|work out) (?:the |an? )?", "", request)
    for solve, form in ((loan, request), (dates, request), (shares, short), (units, short), (transfer, request)):
        try:
            found = solve(form)
        except (ValueError, OverflowError, ZeroDivisionError):
            found = None
        if found:
            return found
    return None
