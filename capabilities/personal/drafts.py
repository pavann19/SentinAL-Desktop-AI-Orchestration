"""Emails and calendar events prepared for the user, who presses Send or Save themselves.

Nothing here can send an email or change a calendar. Without any setup, a filled-in Gmail or
Google Calendar page opens in the browser. With a mailbox connected (SENTINAL_EMAIL_ADDRESS and
SENTINAL_EMAIL_APP_PASSWORD in .env), unread mail can be read and replies are saved as drafts."""
from __future__ import annotations

import email
import email.policy
import imaplib
import os
import re
import webbrowser
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from urllib.parse import urlencode

HOSTS = {"gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com"}
MAX_ADDRESS = 1900  # longer addresses are cut short when Windows opens them
SETUP = ("Your mailbox isn't connected. Create an app password in your Google account's security settings, then put "
         "SENTINAL_EMAIL_ADDRESS and SENTINAL_EMAIL_APP_PASSWORD in the .env file and restart SentinAL. "
         "I can still open a new email already filled in.")


class MailError(Exception):
    """Its message is safe to show."""


def _account() -> tuple[str, str, str]:
    address = os.getenv("SENTINAL_EMAIL_ADDRESS", "").strip(" '\"")
    password = os.getenv("SENTINAL_EMAIL_APP_PASSWORD", "").strip(" '\"").replace(" ", "")
    host = os.getenv("SENTINAL_EMAIL_IMAP", "").strip(" '\"") or HOSTS.get(address.rpartition("@")[2].lower(), "")
    return address, password, host


def mailbox_connected() -> bool:
    return all(_account())


class _Mailbox:
    def __enter__(self):
        address, password, host = _account()
        if not (address and password and host):
            raise MailError(SETUP)
        try:
            self.imap = imaplib.IMAP4_SSL(host, timeout=20)
            self.imap.login(address, password)
        except imaplib.IMAP4.error:
            raise MailError("Your mailbox refused the sign-in. Check the app password in .env.") from None
        except OSError as exc:
            raise MailError(f"I couldn't reach your mailbox: {type(exc).__name__}.") from None
        return self.imap

    def __exit__(self, *_):
        try:
            self.imap.logout()
        except Exception:
            pass


def _text(message) -> str:
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, UnicodeError):
        text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        text = re.sub(r"(?is)<(style|script|head).*?</\1>|<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def read_mail(query: str = "", limit: int = 5) -> list[dict]:
    """The newest unread emails, or those matching some words. Reading does not mark them as read."""
    words = re.sub(r'[^\w@. -]', " ", query).strip()
    unread = not words or words.lower() in {"unread", "new", "inbox", "latest", "recent"}
    with _Mailbox() as imap:
        imap.select("INBOX", readonly=True)
        if unread:
            status, found = imap.uid("search", None, "UNSEEN")
        else:
            imap.literal = words.encode("utf-8")
            status, found = imap.uid("search", "CHARSET", "UTF-8", "TEXT")
        if status != "OK":
            raise MailError("Your mailbox couldn't run that search.")
        mails = []
        for uid in reversed(found[0].split()[-limit:]):
            # PEEK leaves the unread mark alone; the size limit avoids fetching attachments.
            status, data = imap.uid("fetch", uid, "(BODY.PEEK[]<0.200000>)")
            if status != "OK" or not data or not isinstance(data[0], tuple):
                continue
            message = email.message_from_bytes(data[0][1], policy=email.policy.default)
            name, address = parseaddr(str(message.get("Reply-To") or message.get("From") or ""))
            mails.append({"from": name or address, "address": address, "subject": str(message.get("Subject") or "(no subject)")[:150],
                          "date": str(message.get("Date") or "")[:31], "text": _text(message)[:3000],
                          "id": str(message.get("Message-ID") or ""), "references": str(message.get("References") or "")})
        return mails


def _drafts_folder(imap) -> str:
    status, folders = imap.list()
    for line in folders or [] if status == "OK" else []:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else ""
        if r"\Drafts" in text:
            return re.sub(r'^\(.*?\) (?:"[^"]*"|NIL) ', "", text).strip()
    return '"Drafts"'


def _one_line(text: str) -> str:
    return re.sub(r"[\r\n]+", " ", text).strip()


def draft_email(to: str, subject: str, body: str, reply_to: dict | None = None) -> str:
    to, subject = _one_line(to), _one_line(subject)[:200]
    if not body.strip():
        return "ERROR: the email has no text."
    if to and not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+", to):
        return "ERROR: that is not one email address."
    note = "" if to else " I left the recipient empty for you to fill in."
    if mailbox_connected():
        message = EmailMessage()
        message["From"], message["Subject"], message["Date"] = _account()[0], subject, formatdate(localtime=True)
        message["Message-ID"] = make_msgid(domain="sentinal.local")
        if to:
            message["To"] = to
        if reply_to and reply_to.get("id"):
            message["In-Reply-To"] = _one_line(reply_to["id"])
            message["References"] = _one_line(f"{reply_to.get('references', '')} {reply_to['id']}")
        message.set_content(body)
        try:
            with _Mailbox() as imap:
                status, _ = imap.append(_drafts_folder(imap), r"(\Draft)", None, message.as_bytes())
        except MailError as exc:
            return f"ERROR: {exc}"
        if status != "OK":
            return "ERROR: Your mailbox didn't accept the draft."
        return f"The email is saved in your Drafts folder and has not been sent.{note}"
    fields = {"view": "cm", "fs": "1", "to": to, "su": subject}
    address = "https://mail.google.com/mail/?" + urlencode({**fields, "body": body})
    pasted = ""
    if len(address) > MAX_ADDRESS:
        import pyperclip
        pyperclip.copy(body)
        address, pasted = "https://mail.google.com/mail/?" + urlencode(fields), " It was too long to fill in, so the text is copied: press Ctrl+V in the message."
    if not webbrowser.open(address):
        return "ERROR: I couldn't open your browser."
    return f"A new email is open in your browser and has not been sent.{pasted}{note} Check it and press Send."


def calendar_event(title: str, day: str, start: str, end: str = "", place: str = "", details: str = "") -> str:
    """Open a filled-in Google Calendar event, after checking for a clash."""
    from agentic_core.day_plan import PlanError, clock
    from capabilities.personal import calendar_feed
    title = _one_line(title)[:200]
    if not title:
        return "ERROR: the event needs a title."
    try:
        date = datetime.fromisoformat(day.strip()[:10])
        begin = date + timedelta(minutes=clock(start))
        finish = date + timedelta(minutes=clock(end)) if end.strip() else begin + timedelta(hours=1)
    except (ValueError, PlanError) as exc:
        return f"ERROR: {exc}. Give the day as YYYY-MM-DD and times such as 14:30."
    if finish <= begin:
        finish += timedelta(days=1)
    if finish.astimezone() < datetime.now().astimezone():
        return "ERROR: that time has already passed."
    clash = ""
    if calendar_feed.configured():
        try:
            busy = [event for event in calendar_feed.events(begin.astimezone(), finish.astimezone())
                    if not event.all_day and event.start < finish.astimezone() and event.end > begin.astimezone()]
            clash = f" It overlaps with {' and '.join(event.title for event in busy[:2])}." if busy else " Nothing else is on your calendar then."
        except calendar_feed.CalendarError:
            clash = " I couldn't check your calendar for a clash."
    form = "%Y%m%dT%H%M%S"
    address = "https://calendar.google.com/calendar/render?" + urlencode({
        "action": "TEMPLATE", "text": title, "dates": f"{begin.strftime(form)}/{finish.strftime(form)}",
        "location": _one_line(place)[:200], "details": details[:600]})
    if not webbrowser.open(address):
        return "ERROR: I couldn't open your browser."
    when = f"{begin.strftime('%A')} {begin.day} {begin.strftime('%B')}, {calendar_feed._clock(begin)} to {calendar_feed._clock(finish)}"
    return f"The event '{title}' for {when} is open in Google Calendar but not saved yet.{clash} The user must press Save."
