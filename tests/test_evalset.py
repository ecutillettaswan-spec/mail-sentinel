from datetime import date

from helpers import FakeMailbox, email, make_cfg

from sentinel.evalset import (
    EvalMessage,
    labeled_category,
    load_labels,
    load_messages,
    merge_labels,
    pick_messages,
    pull_folder,
    save_labels,
    save_messages,
)

TODAY = date(2026, 12, 6)


def mailbox():
    return FakeMailbox(
        {
            1: email("Example State <admissions@example.edu>", "Application incomplete"),
            2: email("Shop <deals@shop.example>", "50% off"),
            3: email("News <news@abcexample.edu>", "Not our college (substring trap)"),
            4: email("Example State <hello@mail.example.edu>", "Visit campus!"),
            5: email("Friend <friend@x.example>", "lunch?"),
            6: email("Bank <alerts@bank.example>", "Statement ready"),
        },
        flagged=[2],
    )


def test_pick_messages_sources():
    cfg = make_cfg()
    icloud = cfg.accounts[0]
    picked = pick_messages(mailbox(), icloud, "inbox", cfg, TODAY)
    assert picked[4] == {"recent", "college"}
    assert picked[5] == {"recent"} and picked[6] == {"recent"}
    assert picked[2] == {"flagged"}
    assert picked[1] == {"college"}
    assert 3 not in picked  # "example.edu" appears inside abcexample.edu: filtered out


def test_pick_respects_caps_and_folder_sizes():
    cfg = make_cfg(college_mail_max=1, flagged_max=0)
    picked = pick_messages(mailbox(), cfg.accounts[0], "junk", cfg, TODAY)
    assert picked == {6: {"recent"}, 4: {"college"}}  # junk: newest 1, college cap 1


def test_pull_folder_fetches_new_only_and_peeks():
    cfg = make_cfg()
    box = mailbox()
    existing: dict[str, EvalMessage] = {}
    new, counts = pull_folder(box, cfg.accounts[0], "inbox", "INBOX", cfg, existing, TODAY)
    assert counts["new"] == len(new) == 5
    assert all(m.key.startswith("icloud/inbox/7/") for m in new)
    first = next(m for m in new if m.key.endswith("/1"))
    assert first.body == "Hello there."
    assert first.header_bytes().startswith(b"From: Example State")
    assert all(items[0].startswith("BODY.PEEK") for items in box.fetch_items)

    existing = {m.key: m for m in new}
    again, counts = pull_folder(box, cfg.accounts[0], "inbox", "INBOX", cfg, existing, TODAY)
    assert again == [] and counts["new"] == 0


def test_messages_round_trip(tmp_path):
    m = EvalMessage(key="icloud/inbox/7/1", account="icloud", provider="icloud", folder="inbox",
                    sources=["recent"], headers="Subject: caf\xe9\r\n\r\n", body="hi \U0001F389")
    save_messages({m.key: m}, tmp_path)
    loaded = load_messages(tmp_path)[m.key]
    assert loaded == m
    assert loaded.header_bytes() == b"Subject: caf\xe9\r\n\r\n"  # bytes survive exactly


def test_labels_round_trip_and_merge_keeps_existing(tmp_path):
    msgs = {
        k: EvalMessage(key=k, account="icloud", provider="icloud", folder="inbox", sources=["recent"],
                       received="2026-12-01T09:00:00",
                       headers='From: "Doe, Jane" <j@x.example>\r\nSubject: Hi, "you"\r\n\r\n', body="")
        for k in ["a", "b"]
    }
    rows = merge_labels(msgs, {})
    assert rows["a"]["from"] == "Doe, Jane <j@x.example>"
    assert rows["a"]["subject"] == 'Hi, "you"'
    rows["a"]["category"] = "Urgent"
    rows["a"]["notes"] = "portal update,\nreal one"
    save_labels(rows, tmp_path)

    loaded = load_labels(tmp_path)
    assert loaded["a"]["notes"] == "portal update,\nreal one"
    assert labeled_category(loaded["a"]) == "urgent"   # case-insensitive
    assert labeled_category(loaded["b"]) is None

    msgs["c"] = msgs["a"].model_copy(update={"key": "c"})
    merged = merge_labels(msgs, loaded)
    assert merged["a"]["category"] == "Urgent"        # untouched
    assert merged["c"]["category"] == ""
    assert list(merged) == ["a", "b", "c"]


def test_labels_written_with_bom_for_excel(tmp_path):
    save_labels({}, tmp_path)
    assert (tmp_path / "labels.csv").read_bytes().startswith(b"\xef\xbb\xbfkey,")


def test_unknown_category_is_unlabeled():
    assert labeled_category({"category": "maybe"}) is None
