"""Twice-daily digest of important emails (build step 7): `python -m sentinel digest`.

Stateless like the rest: an email belongs in the digest if `run --live` tagged it
important ($AIImportant on iCloud, label AI/Important on Gmail) and it isn't tagged as
already digested. After the digest is sent, those emails get $AIDigested / AI/Digested.
Send first, then tag: if tagging fails, an email repeats in the next digest rather than
being skipped.

The digest only ever goes to your own address, through your own iCloud mail server
(CLAUDE.md: never send mail except the digest to my own address).
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from imapclient import IMAPClient

from .config import Account, Personal
from .mailbox import FETCH_BATCH, category_keyword, gmail_label
from .prefilter import canonical_address, extract_facts

DIGESTED_KEYWORD = "$AIDigested"
DIGESTED_LABEL = "AI/Digested"
LOOKBACK_DAYS = 7
SMTP_HOSTS = {"icloud": ("smtp.mail.me.com", 587), "gmail": ("smtp.gmail.com", 587)}
_EMPTY = Personal()


@dataclass
class DigestItem:
    account: str          # display label, e.g. "iCloud"
    uid: int
    received: datetime | None
    sender: str
    subject: str


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def pending_items(client: IMAPClient, account: Account, today: date) -> list[DigestItem]:
    """Important, not-yet-digested emails in the selected Inbox from the last week."""
    ids = client.search(["SINCE", today - timedelta(days=LOOKBACK_DAYS)])
    wanted = []
    for start in range(0, len(ids), FETCH_BATCH):
        chunk = ids[start : start + FETCH_BATCH]
        if account.provider == "gmail":
            labels = client.get_gmail_labels(chunk)
            for uid in chunk:
                have = {_text(label) for label in labels.get(uid, ())}
                if gmail_label("important") in have and DIGESTED_LABEL not in have:
                    wanted.append(uid)
        else:
            flags = client.get_flags(chunk)
            for uid in chunk:
                have = {_text(flag) for flag in flags.get(uid, ())}
                if category_keyword("important") in have and DIGESTED_KEYWORD not in have:
                    wanted.append(uid)

    items = []
    for start in range(0, len(wanted), FETCH_BATCH):
        data = client.fetch(wanted[start : start + FETCH_BATCH], ["BODY.PEEK[HEADER]", "INTERNALDATE"])
        for uid, item in data.items():
            f = extract_facts(item.get(b"BODY[HEADER]", b""), account_id=account.id,
                              provider=account.provider, personal=_EMPTY)
            items.append(DigestItem(
                account=account.display, uid=uid, received=item.get(b"INTERNALDATE"),
                sender=f.from_name or f.from_address or "(unknown sender)",
                subject=f.subject or "(no subject)",
            ))
    return sorted(items, key=lambda i: i.received or datetime.min)


def mark_digested(client: IMAPClient, provider: str, uids: list[int]) -> None:
    if not uids:
        return
    if provider == "gmail":
        client.add_gmail_labels(uids, [DIGESTED_LABEL], silent=True)
    else:
        client.add_flags(uids, [DIGESTED_KEYWORD], silent=True)


def compose(items: Iterable[DigestItem], sender: str, to: str, tz: str, now: datetime) -> EmailMessage:
    items = list(items)
    zone = ZoneInfo(tz)
    lines = [f"{len(items)} important email{'s' if len(items) != 1 else ''} since the last digest.", ""]
    for account in dict.fromkeys(i.account for i in items):
        lines.append(f"{account}:")
        for i in (x for x in items if x.account == account):
            when = ""
            if i.received:
                local = i.received.astimezone(zone) if i.received.tzinfo else i.received
                when = local.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")
            lines.append(f"  - {i.sender}: {i.subject}" + (f"  ({when})" if when else ""))
        lines.append("")
    lines.append("Sent by Mail Sentinel to your own address. Urgent mail is pushed to your phone, "
                 "not listed here.")

    msg = EmailMessage()
    msg["Subject"] = f"Mail Sentinel digest: {len(items)} important"
    msg["From"] = sender
    msg["To"] = to
    msg["Date"] = now.astimezone(zone).strftime("%a, %d %b %Y %H:%M:%S %z")
    msg.set_content("\n".join(lines))
    return msg


def is_due(now_local: datetime, times: Iterable[str], window_minutes: int = 60) -> bool:
    """True if a digest time ("07:30") passed within the last `window_minutes`.

    The schedule fires a little after each digest time in both summer and winter UTC
    offsets; this check picks the run that matches local time and skips the other.
    """
    minutes_now = now_local.hour * 60 + now_local.minute
    for t in times:
        hour, minute = (int(x) for x in t.split(":"))
        if 0 <= (minutes_now - (hour * 60 + minute)) % (24 * 60) < window_minutes:
            return True
    return False


class DigestError(Exception):
    pass


def check_recipient(to: str, own_addresses: Iterable[str]) -> None:
    """The digest may only go to one of your own configured addresses."""
    if canonical_address(to) not in {canonical_address(a) for a in own_addresses if a}:
        raise DigestError("The digest can only be sent to one of your own account addresses.")


def send(msg: EmailMessage, provider: str, user: str, password: str,
         smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP) -> None:
    host, port = SMTP_HOSTS[provider]
    try:
        with smtp_factory(host, port, timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(user, password)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise DigestError(f"couldn't send the digest ({type(exc).__name__})") from exc
