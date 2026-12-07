"""Accuracy test set: real mail pulled read-only, plus your hand labels.

Files (gitignored; they stay on this computer):
  eval/data/messages.jsonl  one email per line: raw headers + body text
  eval/data/labels.csv      your labels: category, and Apple Mail's category for iCloud
"""

from __future__ import annotations

import csv
import io
import os
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from imapclient import IMAPClient
from pydantic import BaseModel

from .categories import APPLE_CATEGORIES, CATEGORIES
from .config import ROOT, Account, Config, Personal
from .mailbox import fetch_headers, fetch_messages, recent_ids
from .messages import body_text, header_bytes
from .prefilter import domain_matches, extract_facts

EVAL_DIR = ROOT / "eval" / "data"
MESSAGES_FILE = "messages.jsonl"
LABELS_FILE = "labels.csv"
LABEL_FIELDS = [
    "key", "account", "folder", "date", "from", "subject",
    "category", "apple_category", "notes",
]
_EMPTY = Personal()


class EvalMessage(BaseModel):
    key: str
    account: str
    provider: str
    folder: str
    sources: list[str]  # why it was picked: recent, college, flagged
    received: str = ""
    size: int = 0
    headers: str  # raw header bytes decoded as latin-1, so they round-trip exactly
    body: str

    def header_bytes(self) -> bytes:
        return self.headers.encode("latin-1")


def message_key(account_id: str, folder: str, uidvalidity: int, uid: int) -> str:
    return f"{account_id}/{folder}/{uidvalidity}/{uid}"


# ------------------------------------------------------------ files


def _atomic_write(path: Path, text: str, encoding: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding=encoding, newline="") as f:
        f.write(text)
    os.replace(tmp, path)  # PermissionError if Excel has the file open


def load_messages(directory: Path = EVAL_DIR) -> dict[str, EvalMessage]:
    path = directory / MESSAGES_FILE
    if not path.exists():
        return {}
    messages = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                m = EvalMessage.model_validate_json(line)
                messages[m.key] = m
    return messages


def save_messages(messages: dict[str, EvalMessage], directory: Path = EVAL_DIR) -> None:
    text = "".join(m.model_dump_json() + "\n" for m in messages.values())
    _atomic_write(directory / MESSAGES_FILE, text, "utf-8")


def load_labels(directory: Path = EVAL_DIR) -> dict[str, dict[str, str]]:
    path = directory / LABELS_FILE
    if not path.exists():
        return {}
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            key = (row.get("key") or "").strip()
            if key:
                rows[key] = {field: (row.get(field) or "").strip() for field in LABEL_FIELDS}
    return rows


def save_labels(rows: dict[str, dict[str, str]], directory: Path = EVAL_DIR) -> None:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=LABEL_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows.values())
    # utf-8-sig so Excel shows accents and emoji correctly
    _atomic_write(directory / LABELS_FILE, buf.getvalue(), "utf-8-sig")


def labeled_category(row: dict[str, str]) -> str | None:
    value = row.get("category", "").strip().lower()
    return value if value in CATEGORIES else None


def labeled_apple(row: dict[str, str]) -> str | None:
    value = row.get("apple_category", "").strip().lower()
    return value if value in APPLE_CATEGORIES else None


def merge_labels(
    messages: dict[str, EvalMessage], labels: dict[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    """Add a blank row for every message that has none. Existing labels are kept."""
    rows = dict(labels)
    for key, m in messages.items():
        if key in rows:
            continue
        f = extract_facts(m.header_bytes(), account_id=m.account, provider=m.provider, personal=_EMPTY)
        sender = f"{f.from_name} <{f.from_address}>" if f.from_name else f.from_address
        rows[key] = {
            "key": key, "account": m.account, "folder": m.folder, "date": m.received[:16],
            "from": sender, "subject": f.subject,
            "category": "", "apple_category": "", "notes": "",
        }
    return rows


# ------------------------------------------------------------ pulling


def _sender_domain(raw_headers: bytes) -> str:
    return extract_facts(raw_headers, account_id="", provider="", personal=_EMPTY).from_domain


def pick_messages(
    client: IMAPClient, account: Account, which: str, cfg: Config, today: date
) -> dict[int, set[str]]:
    """UIDs to include from the selected folder, with the reason(s) for each."""
    settings, personal = cfg.eval, cfg.personal
    picked: dict[int, set[str]] = {}

    def add(uids, source):
        for uid in uids:
            picked.setdefault(uid, set()).add(source)

    newest = settings.inbox.get(account.id, 0) if which == "inbox" else settings.junk
    add(recent_ids(client, newest), "recent")

    if settings.flagged_max > 0:
        add(client.search(["FLAGGED"])[-settings.flagged_max :], "flagged")

    domains = [d for org in [*personal.applied_colleges, *personal.application_platforms] for d in org.domains]
    if settings.college_mail_max > 0 and domains:
        since = today - timedelta(days=settings.college_mail_days)
        candidates: set[int] = set()
        for domain in domains:
            candidates.update(client.search(["FROM", domain, "SINCE", since]))
        # IMAP FROM is a substring search (bc.edu also hits abc.edu): keep real matches.
        headers = fetch_headers(client, sorted(candidates))
        real = sorted(uid for uid, raw in headers.items() if domain_matches(_sender_domain(raw), domains))
        add(real[-settings.college_mail_max :], "college")

    return picked


def pull_folder(
    client: IMAPClient,
    account: Account,
    which: str,
    folder_name: str,
    cfg: Config,
    existing: dict[str, EvalMessage],
    today: date,
) -> tuple[list[EvalMessage], Counter]:
    """Fetch picked messages not already in the set. Read-only throughout."""
    info = client.select_folder(folder_name, readonly=True)
    uidvalidity = int(info.get(b"UIDVALIDITY", 0))
    picked = pick_messages(client, account, which, cfg, today)

    counts: Counter = Counter(picked=len(picked))
    new_ids = []
    for uid, sources in picked.items():
        counts.update(sources)
        key = message_key(account.id, which, uidvalidity, uid)
        if key in existing:
            existing[key].sources = sorted(set(existing[key].sources) | sources)
        else:
            new_ids.append(uid)

    new = []
    for uid, fetched in fetch_messages(client, sorted(new_ids)).items():
        new.append(EvalMessage(
            key=message_key(account.id, which, uidvalidity, uid),
            account=account.id,
            provider=account.provider,
            folder=which,
            sources=sorted(picked[uid]),
            received=fetched.received.isoformat() if fetched.received else "",
            size=fetched.size,
            headers=header_bytes(fetched.raw).decode("latin-1"),
            body=body_text(fetched.raw, cfg.eval.body_chars),
        ))
    counts["new"] = len(new)
    return new, counts
