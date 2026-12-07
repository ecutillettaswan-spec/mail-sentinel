"""The main run against a fake mailbox. The fake has no delete/expunge methods at all, and
refuses any change unless the folder was opened read-write (live mode)."""

import pytest
from helpers import email, make_cfg

from sentinel.alerts import AlertError
from sentinel.classifier import Classification, ClassificationError, Result
from sentinel.pipeline import ARCHIVE, INBOX, Action, decide_action, process_folder

CFG = make_cfg()
ICLOUD, GMAIL = CFG.accounts[0], CFG.accounts[1]


class Box:
    def __init__(self, subjects, processed=(), capabilities=("MOVE",)):
        self.messages = {n: email("Sender <s@x.example>", s) for n, s in enumerate(subjects, 1)}
        self.processed = set(processed)
        self.capabilities = set(capabilities)
        self.folders = {"INBOX"}
        self.readonly = None
        self.changes = []

    # reads
    def select_folder(self, name, readonly=False):
        self.readonly = readonly
        return {b"UIDVALIDITY": 1}

    def search(self, criteria):
        assert criteria[0] == "SINCE"
        return sorted(self.messages)

    def get_flags(self, ids):
        return {i: (b"$AISorted",) if i in self.processed else (b"\\Seen",) for i in ids}

    def get_gmail_labels(self, ids):
        return {i: ["AI/Processed"] if i in self.processed else [] for i in ids}

    def fetch(self, ids, items):
        assert items[0].startswith("BODY.PEEK[]"), "must not mark mail as read"
        return {i: {b"BODY[]<0>": self.messages[i], b"RFC822.SIZE": 1, b"INTERNALDATE": None}
                for i in ids}

    def has_capability(self, capability):
        return capability in self.capabilities

    def list_folders(self, directory="", pattern="*"):
        return [((), b"/", "INBOX")]

    def folder_exists(self, name):
        return name in self.folders

    def find_special_folder(self, flag):
        return "[Gmail]/All Mail"

    def subscribe_folder(self, name):
        pass

    # changes
    def _change(self, *what):
        assert self.readonly is False, f"change in dry-run mode: {what}"
        self.changes.append(what)

    def add_flags(self, uids, flags, silent=False):
        self._change("flags", tuple(uids), tuple(flags))

    def add_gmail_labels(self, uids, labels, silent=False):
        self._change("labels", tuple(uids), tuple(labels))

    def create_folder(self, name):
        self._change("create", name)
        self.folders.add(name)

    def move(self, uids, folder):
        self._change("move", tuple(uids), folder)


class StubClassifier:
    """Category comes from the subject, e.g. "cat:urgent"."""

    def classify(self, facts, folder, body):
        category = facts.subject.split(":", 1)[1]
        if category == "error":
            raise ClassificationError("no answer")
        c = Classification(category=category, written_by_person=False, action_needed=None,
                           reason="r", one_line_summary=f"summary of {category}")
        return Result(final=c, stage1=c, escalation_reasons=[])


class StubPushover:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, alert):
        if self.fail:
            raise AlertError("down")
        self.sent.append(alert)


def run(box, account=ICLOUD, which="inbox", live=True, pushover=None, **kw):
    return process_folder(box, account, "me@icloud.com", which, "INBOX", CFG, StubClassifier(),
                          live, pushover if pushover is not None else StubPushover(), **kw)


@pytest.mark.parametrize("provider,which,category,expected", [
    ("icloud", "inbox", "promo", "AI/Promo"),
    ("icloud", "inbox", "receipts", "AI/Receipts"),
    ("icloud", "inbox", "urgent", None),
    ("icloud", "inbox", "important", None),
    ("icloud", "junk", "important", INBOX),
    ("icloud", "junk", "promo", None),
    ("gmail", "inbox", "promo", ARCHIVE),
    ("gmail", "inbox", "important", None),
    ("gmail", "junk", "urgent", INBOX),
])
def test_decide_action(provider, which, category, expected):
    assert decide_action(provider, which, category, CFG.sorting) == Action(expected)


def test_dry_run_reads_only_and_reports():
    box = Box(["cat:urgent", "cat:promo", "cat:important"])
    counts = run(box, live=False)
    assert box.readonly is True and box.changes == []
    assert counts["new"] == 3 and counts["alert"] == 1 and counts["move"] == 1


def test_live_icloud_alerts_tags_and_moves():
    box, pushover = Box(["cat:urgent", "cat:promo", "cat:important"]), StubPushover()
    counts = run(box, pushover=pushover)
    assert [a.title for a in pushover.sent] == ["URGENT · iCloud"]
    assert pushover.sent[0].message == "summary of urgent"
    assert box.changes == [
        ("flags", (1,), ("$AISorted", "$AIUrgent")),
        ("flags", (2,), ("$AISorted", "$AIPromo")),
        ("create", "AI/Promo"),
        ("move", (2,), "AI/Promo"),
        ("flags", (3,), ("$AISorted", "$AIImportant")),
    ]
    assert counts["alert"] == 1 and counts["move"] == 1


def test_live_gmail_labels_and_archives():
    box = Box(["cat:promo", "cat:important"])
    run(box, account=GMAIL)
    assert box.changes == [
        ("labels", (1,), ("AI/Processed", "AI/Promo")),
        ("move", (1,), "[Gmail]/All Mail"),
        ("labels", (2,), ("AI/Processed", "AI/Important")),
    ]


def test_junk_rescue_moves_real_mail_to_inbox():
    box = Box(["cat:important", "cat:junk"])
    run(box, which="junk")
    assert ("move", (1,), "INBOX") in box.changes
    assert not any(c[0] == "move" and c[1] == (2,) for c in box.changes)


@pytest.mark.parametrize("pushover,problem", [
    (StubPushover(fail=True), "alert failed (retried next run)"),
])
def test_failed_alert_leaves_email_untagged_for_retry(pushover, problem):
    box = Box(["cat:suspicious"])
    counts = run(box, pushover=pushover)
    assert box.changes == [] and counts[problem] == 1


def test_no_pushover_leaves_alertable_email_untagged():
    box = Box(["cat:urgent", "cat:promo"])
    counts = process_folder(box, ICLOUD, "me@icloud.com", "inbox", "INBOX", CFG, StubClassifier(),
                            True, None)
    assert counts["alert not sent: Pushover not set up (retried)"] == 1
    assert all(change[1] != (1,) for change in box.changes)  # urgent untouched
    assert ("move", (2,), "AI/Promo") in box.changes        # promo still sorted


def test_already_processed_is_skipped():
    box = Box(["cat:promo", "cat:promo"], processed={1})
    counts = run(box)
    assert counts["new"] == 1
    assert all(change[1] != (1,) for change in box.changes if change[0] != "create")


def test_unclassifiable_email_untouched():
    box = Box(["cat:error"])
    counts = run(box)
    assert box.changes == [] and counts["couldn't classify (retried next run)"] == 1


def test_server_without_move_tags_but_never_copies_or_deletes():
    box = Box(["cat:promo"], capabilities=())
    counts = run(box)
    assert box.changes[0] == ("flags", (1,), ("$AISorted", "$AIPromo"))
    assert not any(c[0] == "move" for c in box.changes)
    assert any(k.startswith("move failed") for k in counts)


def test_limit_and_show():
    lines = []
    counts = run(Box(["cat:promo", "cat:junk", "cat:important"]), live=False, limit=2, show=lines.append)
    assert counts["new"] == 2 and len(lines) == 2
    assert "promo" in lines[0] and "-> AI/Promo" in lines[0] and "summary of promo" in lines[0]
