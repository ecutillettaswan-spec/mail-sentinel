"""Read-only IMAP access: connect, find folders, count mail.

Nothing in this module changes a mailbox. Folders are opened with EXAMINE
(readonly=True), so the server itself refuses flag changes, and only FLAGS and Gmail
labels are fetched, never message bodies, so nothing is marked as read.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable

from imapclient import IMAPClient
from imapclient.imapclient import ALL, JUNK

from .config import Account, Credentials

PROCESSED_KEYWORD = "$AISorted"   # IMAP keyword on processed mail (iCloud)
PROCESSED_LABEL = "AI/Processed"  # Gmail label on processed mail
MOVED_KEYWORD = "$AIMoved"        # iCloud: we filed it once; if you move it back, it stays put
DELETED_FLAG = r"\Deleted"
FETCH_BATCH = 500


@dataclass
class FolderCounts:
    folder: str        # "inbox" or "junk"
    total: int
    unread: int
    last_7_days: int
    new: int           # received since process_since and not yet processed


def connect(account: Account, creds: Credentials, timeout: float = 30) -> IMAPClient:
    client = IMAPClient(account.host, port=993, ssl=True, timeout=timeout)
    try:
        client.login(creds.user, creds.password)
    except Exception:
        client.shutdown()
        raise
    return client


def resolve_folder(client: IMAPClient, which: str) -> str | None:
    """Server-side name of "inbox", "junk" or "all" (e.g. Gmail's junk is "[Gmail]/Spam")."""
    if which == "inbox":
        return "INBOX"
    return client.find_special_folder(JUNK if which == "junk" else ALL)


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def is_processed(flags: Iterable = (), labels: Iterable = ()) -> bool:
    """True if a message carries either processed marker."""
    return PROCESSED_KEYWORD in {_text(f) for f in flags} or PROCESSED_LABEL in {
        _text(label) for label in labels
    }


def _status_value(status: dict, key: str) -> int:
    return int(status.get(key.encode(), status.get(key, 0)))


def recent_ids(client: IMAPClient, limit: int) -> list[int]:
    """The newest `limit` messages in the selected folder (UIDs grow with arrival)."""
    return client.search(["ALL"])[-limit:] if limit > 0 else []


def fetch_headers(client: IMAPClient, ids: list[int]) -> dict[int, bytes]:
    """Raw header bytes per message. BODY.PEEK never sets the \\Seen (read) flag."""
    headers: dict[int, bytes] = {}
    for start in range(0, len(ids), FETCH_BATCH):
        data = client.fetch(ids[start : start + FETCH_BATCH], ["BODY.PEEK[HEADER]"])
        for msgid, item in data.items():
            headers[msgid] = item.get(b"BODY[HEADER]", b"")
    return headers


@dataclass
class FetchedMessage:
    raw: bytes          # the first max_bytes of the message (headers + start of body)
    size: int           # full size on the server
    received: datetime | None


def fetch_messages(
    client: IMAPClient, ids: list[int], max_bytes: int = 262_144, batch: int = 50
) -> dict[int, FetchedMessage]:
    """Message contents, read-only. BODY.PEEK never marks mail as read, and the partial
    fetch (<0.max_bytes>) skips big attachments."""
    items = [f"BODY.PEEK[]<0.{max_bytes}>", "RFC822.SIZE", "INTERNALDATE"]
    out: dict[int, FetchedMessage] = {}
    for start in range(0, len(ids), batch):
        data = client.fetch(ids[start : start + batch], items)
        for msgid, item in data.items():
            raw = next((v for k, v in item.items() if k.startswith(b"BODY[")), b"") or b""
            out[msgid] = FetchedMessage(
                raw=raw, size=int(item.get(b"RFC822.SIZE", 0)), received=item.get(b"INTERNALDATE")
            )
    return out


def stranded_ids(client: IMAPClient, since: date, categories: Iterable[str]) -> dict[int, str]:
    """iCloud mail in the selected folder that was sorted into one of `categories` but never
    filed (e.g. a move failed), as {uid: category}. Mail we filed before and you moved back
    carries MOVED_KEYWORD and is left alone. Flags are read rather than searched: iCloud's
    SEARCH KEYWORD finds nothing even when the keywords are there."""
    by_keyword = {category_keyword(c): c for c in categories}
    since_ids = client.search(["SINCE", since])
    found: dict[int, str] = {}
    for start in range(0, len(since_ids), FETCH_BATCH):
        for uid, flags in client.get_flags(since_ids[start : start + FETCH_BATCH]).items():
            names = {_text(f) for f in flags}
            if PROCESSED_KEYWORD not in names or MOVED_KEYWORD in names:
                continue
            category = next((c for k, c in by_keyword.items() if k in names), None)
            if category:
                found[uid] = category
    return found


def unprocessed_ids(client: IMAPClient, account: Account, since: date) -> list[int]:
    """Messages in the selected folder received since `since` that carry no processed marker."""
    since_ids = client.search(["SINCE", since])
    new = []
    for start in range(0, len(since_ids), FETCH_BATCH):
        chunk = since_ids[start : start + FETCH_BATCH]
        flags = client.get_flags(chunk)
        labels = client.get_gmail_labels(chunk) if account.provider == "gmail" else {}
        new += [m for m in chunk if not is_processed(flags.get(m, ()), labels.get(m, ()))]
    return new


def count_folder(
    client: IMAPClient,
    account: Account,
    folder_name: str,
    which: str,
    since: date,
    today: date,
) -> FolderCounts:
    status = client.folder_status(folder_name, ["MESSAGES", "UNSEEN"])
    client.select_folder(folder_name, readonly=True)
    last_week = client.search(["SINCE", today - timedelta(days=6)])
    return FolderCounts(
        folder=which,
        total=_status_value(status, "MESSAGES"),
        unread=_status_value(status, "UNSEEN"),
        last_7_days=len(last_week),
        new=len(unprocessed_ids(client, account, since)),
    )


# ---------------------------------------------------------------- changes (--live only)
# Only three kinds of change are ever made: add a marker (keyword or Gmail label), create a
# folder, and move a message. Nothing here deletes mail or touches the \Seen flag. A server
# without MOVE (iCloud) gets the same steps MOVE performs (RFC 6851): copy, then remove just
# that message from the folder it came from, and only after the copy succeeded.


def gmail_label(category: str) -> str:
    return f"AI/{category.title()}"


def category_keyword(category: str) -> str:
    return f"$AI{category.title()}"


def mark_processed(
    client: IMAPClient, provider: str, uids: list[int], category: str, tag_category: bool = True
) -> None:
    """Tag so the message is never processed twice, and (optionally) record its category."""
    if provider == "gmail":
        labels = [PROCESSED_LABEL] + ([gmail_label(category)] if tag_category else [])
        client.add_gmail_labels(uids, labels, silent=True)
    else:
        flags = [PROCESSED_KEYWORD] + ([category_keyword(category)] if tag_category else [])
        client.add_flags(uids, flags, silent=True)


def folder_delimiter(client: IMAPClient) -> str:
    listing = client.list_folders(pattern="INBOX")
    delimiter = listing[0][1] if listing else b"/"
    if isinstance(delimiter, bytes):
        delimiter = delimiter.decode()
    return delimiter or "/"


def ensure_folder(client: IMAPClient, path: str) -> str:
    """Folder for a path like "AI/Promo", created (and subscribed) if missing."""
    name = path.replace("/", folder_delimiter(client))
    if not client.folder_exists(name):
        client.create_folder(name)
        try:
            client.subscribe_folder(name)  # so it shows up in Mail on every device
        except Exception:
            pass
    return name


class MoveIncomplete(RuntimeError):
    """The copy is in the new folder, but the original couldn't be removed (so it's in
    both places; nothing is lost). Don't retry, or copies would pile up."""


def move_messages(client: IMAPClient, uids: list[int], folder: str) -> None:
    """Move messages to `folder`, keeping exactly one copy.

    MOVE when the server has it (Gmail). Otherwise (iCloud) the two-step move: COPY, and
    only once the server has confirmed the copy, mark the originals \\Deleted and remove
    exactly those UIDs with UID EXPUNGE (UIDPLUS), which never touches other messages.
    """
    if client.has_capability("MOVE"):
        client.move(uids, folder)
        return
    if not client.has_capability("UIDPLUS"):
        raise RuntimeError("this mail server supports neither MOVE nor UIDPLUS, so nothing was moved")
    client.copy(uids, folder)  # raises unless the server answered OK: the copy exists
    try:
        client.add_flags(uids, [DELETED_FLAG], silent=True)
        client.uid_expunge(uids)
    except Exception as exc:
        try:
            client.remove_flags(uids, [DELETED_FLAG], silent=True)
        except Exception:
            pass
        raise MoveIncomplete("copied, but the original stayed where it was") from exc
