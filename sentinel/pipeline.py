"""The main run, per account and folder: fetch new mail, classify, alert, tag, sort.

`python -m sentinel run` is a dry run: folders are opened read-only and nothing is sent,
tagged or moved; it reports what it would do. `--live` does it. Order per email:

1. alert (urgent/suspicious). If the alert can't be sent, stop here: the email stays
   untagged, so the next run tries again.
2. tag it processed (+ its category), so it is never handled twice.
3. move it (iCloud folder, Gmail archive, or out of Junk back to the Inbox).

An email that can't be classified is left untouched and retried next run.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Callable

import anthropic
from imapclient import IMAPClient

from .alerts import AlertError, Pushover, build_alert
from .classifier import ClassificationError, Classifier
from .config import Account, Config, Sorting
from .mailbox import (
    ensure_folder,
    fetch_messages,
    mark_processed,
    move_messages,
    resolve_folder,
    unprocessed_ids,
)
from .messages import body_text, header_bytes
from .prefilter import extract_facts
from .safe_log import describe_error

INBOX, ARCHIVE = "INBOX", "ARCHIVE"


@dataclass(frozen=True)
class Action:
    move_to: str | None  # INBOX, ARCHIVE, a folder path like "AI/Promo", or None (stay)


def decide_action(provider: str, which: str, category: str, sorting: Sorting) -> Action:
    if which == "junk":
        return Action(INBOX if category in sorting.rescue_from_junk else None)
    if provider == "gmail":
        return Action(ARCHIVE if category in sorting.gmail_archive else None)
    return Action(sorting.icloud_folders.get(category))


def _destination(client: IMAPClient, move_to: str) -> str:
    if move_to == INBOX:
        return "INBOX"
    if move_to == ARCHIVE:
        folder = resolve_folder(client, "all")  # Gmail's "All Mail": archiving, not deleting
        if not folder:
            raise RuntimeError("couldn't find Gmail's All Mail folder")
        return folder
    return ensure_folder(client, move_to)


def process_folder(
    client: IMAPClient,
    account: Account,
    my_address: str,
    which: str,
    folder_name: str,
    cfg: Config,
    classifier: Classifier,
    live: bool,
    pushover: Pushover | None,
    limit: int | None = None,
    show: Callable[[str], None] | None = None,
) -> Counter:
    counts: Counter = Counter()
    client.select_folder(folder_name, readonly=not live)
    uids = unprocessed_ids(client, account, cfg.process_since)
    if limit:
        uids = uids[:limit]
    counts["new"] = len(uids)
    if not uids:
        return counts

    for uid, fetched in fetch_messages(client, uids).items():
        facts = extract_facts(
            header_bytes(fetched.raw), account_id=account.id, provider=account.provider,
            personal=cfg.personal, my_addresses=[my_address],
        )
        try:
            result = classifier.classify(facts, which, body_text(fetched.raw))
        except (ClassificationError, anthropic.APIError):
            counts["couldn't classify (retried next run)"] += 1
            continue
        category = result.final.category
        counts[category] += 1
        alert = build_alert(category, account.display, result.final.one_line_summary)
        action = decide_action(account.provider, which, category, cfg.sorting)
        if show:
            moved = f" -> {action.move_to}" if action.move_to else ""
            show(f"{account.id:<15} {which:<6} {category:<10}{moved:<15} {result.final.one_line_summary}")

        if not live:
            counts["alert"] += alert is not None
            counts["move"] += action.move_to is not None
            continue

        if alert:
            if pushover is None:
                counts["alert not sent: Pushover not set up (retried)"] += 1
                continue
            try:
                pushover.send(alert)
            except AlertError:
                counts["alert failed (retried next run)"] += 1
                continue
            counts["alert"] += 1

        mark_processed(client, account.provider, [uid], category)
        if action.move_to:
            try:
                move_messages(client, [uid], _destination(client, action.move_to))
                counts["move"] += 1
            except Exception as exc:
                counts[f"move failed: {describe_error(exc)}"] += 1
    return counts
