from datetime import date

import pytest

from sentinel.config import Account
from sentinel.mailbox import count_folder, is_processed

SINCE = date(2026, 12, 1)
TODAY = date(2026, 12, 6)


class ReadOnlyFakeClient:
    """Implements only read calls; anything else (add_flags, move...) raises."""

    def __init__(self, gmail: bool):
        self.gmail = gmail
        self.selected = []
        self.searches = []

    def folder_status(self, name, what):
        return {b"MESSAGES": 120, b"UNSEEN": 7}

    def select_folder(self, name, readonly=False):
        self.selected.append((name, readonly))

    def search(self, criteria):
        self.searches.append(criteria)
        return [1, 2, 3] if criteria == ["SINCE", SINCE] else [1, 2, 3, 4, 5]

    def get_flags(self, ids):
        return {1: (b"\\Seen", b"$AISorted"), 2: (), 3: (b"\\Seen",)}

    def get_gmail_labels(self, ids):
        if not self.gmail:
            raise AssertionError("Gmail labels fetched for a non-Gmail account")
        return {1: [], 2: ["AI/Processed"], 3: ["\\Inbox"]}


def test_is_processed_by_keyword_or_label():
    assert is_processed([b"$AISorted"])
    assert is_processed(labels=["AI/Processed"])
    assert is_processed(labels=[b"AI/Processed"])
    assert not is_processed([b"\\Seen"], ["\\Inbox", "AI/Promo"])


@pytest.mark.parametrize("provider,expected_new", [("icloud", 2), ("gmail", 1)])
def test_count_folder(provider, expected_new):
    client = ReadOnlyFakeClient(gmail=provider == "gmail")
    account = Account(id="x", provider=provider)
    counts = count_folder(client, account, "INBOX", "inbox", SINCE, TODAY)

    assert client.selected == [("INBOX", True)]  # opened read-only
    assert counts.total == 120
    assert counts.unread == 7
    assert counts.last_7_days == 5
    assert counts.new == expected_new
    assert ["SINCE", date(2026, 11, 30)] in client.searches  # today + 6 days back
