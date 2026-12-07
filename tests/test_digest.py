from datetime import date, datetime, timezone

import pytest
from helpers import make_cfg

from sentinel.digest import (
    DIGESTED_KEYWORD,
    DIGESTED_LABEL,
    DigestError,
    DigestItem,
    check_recipient,
    compose,
    is_due,
    mark_digested,
    pending_items,
    send,
)

CFG = make_cfg()
ICLOUD, GMAIL = CFG.accounts[0], CFG.accounts[1]
TODAY = date(2026, 12, 7)


def headers(n):
    return f"From: Sender {n} <s{n}@x.example>\r\nSubject: Subject {n}\r\n\r\n".encode()


class Box:
    def __init__(self, flags=None, labels=None):
        self.flags, self.labels, self.changes, self.fetched = flags or {}, labels or {}, [], []

    def search(self, criteria):
        assert criteria == ["SINCE", date(2026, 11, 30)]
        return sorted(set(self.flags) | set(self.labels))

    def get_flags(self, ids):
        return {i: self.flags.get(i, ()) for i in ids}

    def get_gmail_labels(self, ids):
        return {i: self.labels.get(i, []) for i in ids}

    def fetch(self, ids, items):
        assert items[0] == "BODY.PEEK[HEADER]"
        self.fetched.append(list(ids))
        return {i: {b"BODY[HEADER]": headers(i),
                    b"INTERNALDATE": datetime(2026, 12, 7, 9, i, tzinfo=timezone.utc)} for i in ids}

    def add_flags(self, uids, flags, silent=False):
        self.changes.append(("flags", tuple(uids), tuple(flags)))

    def add_gmail_labels(self, uids, labels, silent=False):
        self.changes.append(("labels", tuple(uids), tuple(labels)))


def test_icloud_pending_are_important_and_not_yet_digested():
    box = Box(flags={1: (b"$AISorted", b"$AIImportant"), 2: (b"$AISorted", b"$AIPromo"),
                     3: (b"$AIImportant", b"$AIDigested"), 4: (b"$AIImportant",)})
    items = pending_items(box, ICLOUD, TODAY)
    assert [(i.uid, i.sender, i.subject, i.account) for i in items] == [
        (1, "Sender 1", "Subject 1", "iCloud"), (4, "Sender 4", "Subject 4", "iCloud")]


def test_gmail_pending_uses_labels():
    box = Box(labels={1: ["AI/Processed", "AI/Important"], 2: ["AI/Important", "AI/Digested"],
                      3: ["AI/Promo"]})
    assert [i.uid for i in pending_items(box, GMAIL, TODAY)] == [1]


def test_mark_digested():
    box = Box()
    mark_digested(box, "icloud", [1, 4])
    mark_digested(box, "gmail", [2])
    mark_digested(box, "gmail", [])
    assert box.changes == [("flags", (1, 4), (DIGESTED_KEYWORD,)), ("labels", (2,), (DIGESTED_LABEL,))]


def test_compose_groups_by_account():
    items = [
        DigestItem("iCloud", 1, datetime(2026, 12, 7, 15, 5, tzinfo=timezone.utc), "Example State", "Aid deadline"),
        DigestItem("Gmail", 2, None, "Canvas", "Assignment graded"),
        DigestItem("iCloud", 3, None, "Shop", "Security alert"),
    ]
    msg = compose(items, "me@icloud.com", "me@icloud.com", "America/Chicago",
                  datetime(2026, 12, 7, 13, 30, tzinfo=timezone.utc))
    text = msg.get_content()
    assert msg["Subject"] == "Mail Sentinel digest: 3 important"
    assert msg["To"] == "me@icloud.com"
    assert text.index("iCloud:") < text.index("Gmail:")
    assert "  - Example State: Aid deadline  (Mon Dec 7, 9:05 AM)" in text  # 15:05 UTC in Chicago
    assert "  - Shop: Security alert" in text


@pytest.mark.parametrize("hhmm,due", [
    ("07:30", True), ("07:55", True), ("08:29", True), ("08:30", False),  # one-hour window
    ("06:30", False), ("17:31", True), ("12:00", False), ("00:10", False),
])
def test_is_due(hhmm, due):
    hour, minute = map(int, hhmm.split(":"))
    assert is_due(datetime(2026, 12, 7, hour, minute), ["07:30", "17:30"]) is due


def test_is_due_across_midnight():
    assert is_due(datetime(2026, 12, 8, 0, 10), ["23:45"])


def test_only_your_own_address():
    check_recipient("Me@iCloud.com", ["me@icloud.com", "other@gmail.com"])
    check_recipient("me@me.com", ["me@icloud.com"])  # same iCloud mailbox
    with pytest.raises(DigestError):
        check_recipient("someone@else.example", ["me@icloud.com"])


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout):
        self.host, self.port, self.calls = host, port, []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user))

    def send_message(self, msg):
        self.calls.append(("send", msg["To"]))


def test_send_uses_tls_then_login():
    msg = compose([], "me@icloud.com", "me@icloud.com", "America/Chicago", datetime.now(timezone.utc))
    send(msg, "icloud", "me@icloud.com", "pw", smtp_factory=FakeSMTP)
    smtp = FakeSMTP.instances[-1]
    assert (smtp.host, smtp.port) == ("smtp.mail.me.com", 587)
    assert smtp.calls == ["starttls", ("login", "me@icloud.com"), ("send", "me@icloud.com")]


def test_send_failure_raises_digest_error():
    def broken(*args, **kwargs):
        raise OSError("network down")

    with pytest.raises(DigestError, match="couldn't send"):
        send(compose([], "a@icloud.com", "a@icloud.com", "UTC", datetime.now(timezone.utc)),
             "icloud", "a@icloud.com", "pw", smtp_factory=broken)
