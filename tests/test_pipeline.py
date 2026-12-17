"""The main run against a fake mailbox. The fake refuses any change unless the folder was
opened read-write (live mode). Its only removal is UID EXPUNGE of named messages, which the
two-step move (copy, then remove the original) needs on servers without MOVE."""

import pytest
from helpers import email, make_cfg

from sentinel.alerts import AlertError
from sentinel.classifier import Classification, ClassificationError, Result
from sentinel.config import Sorting
from sentinel.pipeline import ARCHIVE, INBOX, Action, decide_action, process_folder

CFG = make_cfg()
ICLOUD, GMAIL = CFG.accounts[0], CFG.accounts[1]


class Box:
    def __init__(self, subjects, processed=(), capabilities=("MOVE",), flags=None, fail=()):
        self.messages = {n: email("Sender <s@x.example>", s) for n, s in enumerate(subjects, 1)}
        self.flags = {n: {"$AISorted"} if n in processed else set() for n in self.messages}
        for uid, extra in (flags or {}).items():
            self.flags[uid] |= set(extra)
        self.capabilities = set(capabilities)
        self.fail = set(fail)  # method names that raise, e.g. {"copy"}
        self.folders = {"INBOX"}
        self.readonly = None
        self.changes = []

    # reads
    def select_folder(self, name, readonly=False):
        self.readonly = readonly
        return {b"UIDVALIDITY": 1}

    def search(self, criteria):
        # Like iCloud: only SINCE. (Its SEARCH KEYWORD silently finds nothing.)
        assert criteria[0] == "SINCE" and len(criteria) == 2, criteria
        return sorted(self.messages)

    def get_flags(self, ids):
        return {i: tuple(f.encode() for f in sorted(self.flags[i])) or (b"\\Seen",) for i in ids}

    def get_gmail_labels(self, ids):
        return {i: ["AI/Processed"] if "$AISorted" in self.flags[i] else [] for i in ids}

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

    def _maybe_fail(self, name):
        if name in self.fail:
            raise RuntimeError(f"{name} refused")

    def add_flags(self, uids, flags, silent=False):
        self._maybe_fail("add_flags")
        self._change("flags", tuple(uids), tuple(flags))
        for uid in uids:
            self.flags[uid] |= set(flags)

    def remove_flags(self, uids, flags, silent=False):
        self._change("unflag", tuple(uids), tuple(flags))
        for uid in uids:
            self.flags[uid] -= set(flags)

    def add_gmail_labels(self, uids, labels, silent=False):
        self._change("labels", tuple(uids), tuple(labels))

    def create_folder(self, name):
        self._change("create", name)
        self.folders.add(name)

    def move(self, uids, folder):
        self._change("move", tuple(uids), folder)

    def copy(self, uids, folder):
        self._maybe_fail("copy")
        self._change("copy", tuple(uids), folder)

    def uid_expunge(self, uids):
        self._maybe_fail("uid_expunge")
        assert all("\\Deleted" in self.flags[u] for u in uids), "expunge only what was just copied"
        self._change("expunge", tuple(uids))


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
        ("flags", (2,), ("$AIMoved",)),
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


def test_server_without_move_or_uidplus_tags_but_never_copies_or_removes():
    box = Box(["cat:promo"], capabilities=())
    counts = run(box)
    assert box.changes[0] == ("flags", (1,), ("$AISorted", "$AIPromo"))
    assert not any(c[0] in ("move", "copy", "expunge") for c in box.changes)
    assert box.changes[-1] == ("unflag", (1,), ("$AIMoved",))  # so a later run retries
    assert any(k.startswith("move failed") for k in counts)


def test_icloud_two_step_move_copies_then_removes_only_that_email():
    box = Box(["cat:promo", "cat:important"], capabilities=("UIDPLUS",))
    counts = run(box)
    assert box.changes == [
        ("flags", (1,), ("$AISorted", "$AIPromo")),
        ("create", "AI/Promo"),
        ("flags", (1,), ("$AIMoved",)),
        ("copy", (1,), "AI/Promo"),
        ("flags", (1,), ("\\Deleted",)),
        ("expunge", (1,)),
        ("flags", (2,), ("$AISorted", "$AIImportant")),
    ]
    assert counts["move"] == 1


def test_failed_copy_removes_nothing_and_retries_later():
    box = Box(["cat:promo"], capabilities=("UIDPLUS",), fail={"copy"})
    counts = run(box)
    assert not any(c[0] == "expunge" or c[2:] == (("\\Deleted",),) for c in box.changes)
    assert "$AIMoved" not in box.flags[1]  # the next run's catch-up finds it again
    assert any(k.startswith("move failed") for k in counts)
    box.fail.clear()
    assert run(box)["move"] == 1


def test_failed_removal_keeps_both_copies_and_never_copies_again():
    box = Box(["cat:promo"], capabilities=("UIDPLUS",), fail={"uid_expunge"})
    counts = run(box)
    assert ("unflag", (1,), ("\\Deleted",)) in box.changes  # original stays visible
    assert "$AIMoved" in box.flags[1]                       # not stranded: no second copy
    assert any(k.startswith("move failed") for k in counts)
    box.fail.clear()
    copies = sum(c[0] == "copy" for c in box.changes)
    run(box)
    assert sum(c[0] == "copy" for c in box.changes) == copies


def test_catch_up_files_stranded_mail_but_not_mail_you_moved_back():
    stranded = {"$AISorted", "$AIPromo"}
    box = Box(["x", "y", "z"], flags={1: stranded, 2: stranded | {"$AIMoved"},
                                      3: {"$AISorted", "$AIImportant"}})
    preview = run(Box(["x"], flags={1: stranded}), live=False)
    assert preview["move"] == 1
    counts = run(box)
    assert counts["new"] == 0 and counts["move"] == 1
    assert box.changes == [
        ("create", "AI/Promo"),
        ("flags", (1,), ("$AIMoved",)),
        ("move", (1,), "AI/Promo"),
    ]


def test_catch_up_rescues_real_mail_left_in_junk():
    box = Box(["x"], flags={1: {"$AISorted", "$AIImportant"}})
    run(box, which="junk")
    assert ("move", (1,), "INBOX") in box.changes


def test_gmail_has_no_catch_up_and_no_moved_mark():
    box = Box(["x"], flags={1: {"$AISorted", "$AIPromo"}})
    run(box, account=GMAIL)
    assert box.changes == []


@pytest.mark.parametrize("account,marker", [
    (ICLOUD, ("flags", ("$AISorted",))),
    (GMAIL, ("labels", ("AI/Processed",))),
])
def test_alerts_only_mode_marks_processed_and_nothing_else(account, marker):
    cfg = CFG.model_copy(update={"sorting": Sorting(tag_categories=False)})
    box, pushover = Box(["cat:urgent", "cat:promo", "cat:junk"]), StubPushover()
    process_folder(box, account, "me@icloud.com", "inbox", "INBOX", cfg, StubClassifier(),
                   True, pushover)
    kind, values = marker
    assert box.changes == [(kind, (n,), values) for n in (1, 2, 3)]  # no moves, no category tags
    assert [a.title.split(" · ")[0] for a in pushover.sent] == ["URGENT"]
    junk = Box(["cat:important"])
    process_folder(junk, account, "me@icloud.com", "junk", "INBOX", cfg, StubClassifier(), True, pushover)
    assert junk.changes == [(kind, (1,), values)]  # nothing rescued out of Junk either


def test_limit_and_show():
    lines = []
    counts = run(Box(["cat:promo", "cat:junk", "cat:important"]), live=False, limit=2, show=lines.append)
    assert counts["new"] == 2 and len(lines) == 2
    assert "promo" in lines[0] and "-> AI/Promo" in lines[0] and "summary of promo" in lines[0]
