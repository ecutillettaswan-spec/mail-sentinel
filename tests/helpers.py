"""Shared test fixtures. Everything here is made up (this repo is public)."""

from datetime import datetime

from sentinel.config import Config
from sentinel.messages import header_bytes


def make_cfg(**eval_settings) -> Config:
    return Config.model_validate({
        "timezone": "America/Chicago",
        "process_since": "2026-12-01",
        "folders": ["inbox", "junk"],
        "models": {"fast": "claude-haiku-5-5", "careful": "claude-opus-5-5"},
        "accounts": [
            {"id": "icloud", "label": "iCloud", "provider": "icloud"},
            {"id": "gmail_personal", "label": "Gmail", "provider": "gmail"},
        ],
        "alerts": {},
        "sorting": {
            "icloud_folders": {"promo": "AI/Promo", "junk": "AI/Junk", "receipts": "AI/Receipts"},
            "gmail_archive": ["promo", "junk", "receipts"],
            "rescue_from_junk": ["urgent", "important", "personal"],
        },
        "eval": {"inbox": {"icloud": 3}, "junk": 1, "college_mail_max": 2, "flagged_max": 5,
                 **eval_settings},
        "personal": {"applied_colleges": [{"name": "Example State University",
                                           "domains": ["example.edu"]}]},
    })


def email(sender: str, subject: str, body: str = "Hello there.", extra: str = "") -> bytes:
    return (
        f"From: {sender}\r\nTo: me@icloud.com\r\nSubject: {subject}\r\n{extra}"
        "Content-Type: text/plain; charset=utf-8\r\n\r\n" + body + "\r\n"
    ).encode()


class FakeMailbox:
    """Read-only IMAP fake. Any call that could change the mailbox raises."""

    def __init__(self, messages: dict[int, bytes], flagged=()):
        self.messages = messages
        self.flagged = set(flagged)
        self.fetch_items = []

    def select_folder(self, name, readonly=False):
        assert readonly, "folders must be opened read-only"
        return {b"UIDVALIDITY": 7}

    def search(self, criteria):
        if criteria == ["ALL"]:
            return sorted(self.messages)
        if criteria == ["FLAGGED"]:
            return sorted(self.flagged)
        if criteria[0] == "FROM":
            needle = criteria[1].encode()
            return sorted(u for u, raw in self.messages.items() if needle in header_bytes(raw))
        raise AssertionError(f"unexpected search {criteria}")

    def fetch(self, ids, items):
        self.fetch_items.append(items)
        if items == ["BODY.PEEK[HEADER]"]:
            return {i: {b"BODY[HEADER]": header_bytes(self.messages[i])} for i in ids}
        assert items[0].startswith("BODY.PEEK[]<0."), items
        return {
            i: {b"BODY[]<0>": self.messages[i], b"RFC822.SIZE": len(self.messages[i]),
                b"INTERNALDATE": datetime(2026, 12, 1, 9, 0) }
            for i in ids
        }
