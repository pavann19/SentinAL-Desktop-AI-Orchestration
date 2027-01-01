"""Weather and headlines. No keys needed; only the city or topic is sent."""
from __future__ import annotations

import html
import re

import httpx

_CODES = ((0, "clear"), (3, "partly cloudy"), (48, "foggy"), (57, "drizzling"), (67, "raining"),
          (77, "snowing"), (82, "showery"), (86, "snowy"), (99, "stormy"))


def _describe(code: int) -> str:
    return next((text for limit, text in _CODES if code <= limit), "unsettled")


def locate(city: str) -> dict | None:
    reply = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                      params={"name": city, "count": 1}, timeout=8)
    reply.raise_for_status()
    found = reply.json().get("results")
    return found[0] if found else None


def clock(place_name: str) -> str:
    """The time somewhere else, worked out from its time zone rather than looked up on a page."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        place = locate(place_name)
        if not place:
            return f"ERROR: I couldn't find a place called {place_name}."
        there = datetime.now(ZoneInfo(place["timezone"]))
    except Exception as exc:
        return f"ERROR: I couldn't look up the time there: {type(exc).__name__}."
    here = datetime.now().astimezone()
    day = (there.date() - here.date()).days
    return (f"It's {there.strftime('%I:%M %p').lstrip('0')}{ {1: ' tomorrow', -1: ' yesterday'}.get(day, '')} "
            f"in {place['name']}.")


def weather(city: str = "", day: int = 0) -> str:
    from capabilities.personal import profile
    city = city or profile.load().get("city", "")
    if not city:
        return "ERROR: I don't know your city yet. Say, for example, 'my city is Hyderabad'."
    try:
        place = locate(city)
        if not place:
            return f"ERROR: I couldn't find a place called {city}."
        reply = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=8, params={
            "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto", "forecast_days": 3,
            "current": "temperature_2m,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"})
        reply.raise_for_status()
        data = reply.json()
        daily = data["daily"]
        high, low = daily["temperature_2m_max"][day], daily["temperature_2m_min"][day]
        rain = daily["precipitation_probability_max"][day] or 0
        if day:
            when = "Tomorrow" if day == 1 else "The day after tomorrow"
            text = f"{when} in {place['name']}: {_describe(daily['weather_code'][day])}, {low:.0f} to {high:.0f} degrees"
        else:
            now = data["current"]
            text = (f"It's {now['temperature_2m']:.0f} degrees and {_describe(now['weather_code'])} in "
                    f"{place['name']}, with a high of {high:.0f}")
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        return f"ERROR: I couldn't reach the weather service: {type(exc).__name__}."
    return text + (f". There's a {rain:.0f} percent chance of rain, so take an umbrella." if rain >= 50 else
                   f", and a {rain:.0f} percent chance of rain.")


def headlines(topic: str = "", count: int = 3) -> str:
    """Google News' public feed, for the user's own country once their city is known."""
    from capabilities.personal import profile
    country = profile.load().get("country_code") or "US"
    try:
        reply = httpx.get("https://news.google.com/rss" + ("/search" if topic else ""), timeout=8, follow_redirects=True,
                          params={**({"q": f"{topic} when:7d"} if topic else {}), "hl": "en-US" if country == "US" else f"en-{country}",
                                  "gl": country, "ceid": f"{country}:en"})
        reply.raise_for_status()
    except httpx.HTTPError as exc:
        return f"ERROR: I couldn't fetch the news: {type(exc).__name__}."
    titles: list[str] = []
    for raw in re.findall(r"<item>\s*<title>(.*?)</title>", reply.text[:2_000_000], re.DOTALL):
        title = html.unescape(raw).rsplit(" - ", 1)[0].strip().rstrip(".")
        if len(title) > 20 and title not in titles:
            titles.append(title)
    if not titles:
        return "ERROR: I couldn't find any headlines just now."
    return "In the news: " + ". ".join(titles[:count]) + "."
