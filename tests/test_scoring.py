from helpers import make_cfg

from sentinel.evalset import EvalMessage
from sentinel.prefilter import extract_facts
from sentinel.scoring import (
    baseline_category,
    load_predictions,
    score,
    summary_lines,
    write_predictions,
    write_report,
)


def row(key, category, apple=""):
    return {"key": key, "account": "icloud", "folder": "inbox", "date": "2026-12-01",
            "from": "A <a@x.example>", "subject": f"subject {key}", "category": category,
            "apple_category": apple, "notes": ""}


LABELS = {
    "u1": row("u1", "urgent", "primary"),
    "u2": row("u2", "urgent", "updates"),
    "p1": row("p1", "promo", "promotions"),
    "p2": row("p2", "promo", "primary"),
    "s1": row("s1", "suspicious"),
    "r1": row("r1", "receipts", "transactions"),
    "x1": row("x1", ""),          # unlabeled: ignored
    "x2": row("x2", "whatever"),  # not a category: ignored
}
PREDICTIONS = {"u1": "urgent", "u2": "important", "p1": "promo", "p2": "urgent",
               "s1": "promo", "x1": "promo"}
PROVIDERS = {k: "icloud" for k in LABELS}


def test_score_counts():
    s = score(LABELS, PREDICTIONS, PROVIDERS)
    assert s.labeled == 6
    assert s.scored == 5 and s.missing_predictions == 1  # r1 has no prediction
    assert s.correct == 2
    assert s.missed_urgent == ["u2"]
    assert s.false_urgent == ["p2"]
    assert s.missed_suspicious == ["s1"]
    urgent = s.per_category["urgent"]
    assert (urgent.support, urgent.predicted, urgent.correct) == (2, 2, 1)
    assert urgent.precision == 0.5 and urgent.recall == 0.5
    assert s.confusion[("urgent", "important")] == 1
    # outcome tiers: u1 alert=alert, u2 alert->digest, p1 file=file, p2 file->alert, s1 alert->file
    assert s.tier_correct == 2
    assert s.tier_confusion[("alert", "digest")] == 1 and s.tier_confusion[("file", "alert")] == 1


def test_promo_and_junk_count_as_one_in_lenient_accuracy():
    labels = {"a": row("a", "junk"), "b": row("b", "promo"), "c": row("c", "urgent")}
    s = score(labels, {"a": "promo", "b": "promo", "c": "junk"})
    assert s.correct == 1 and s.lenient_correct == 2


def test_apple_comparison():
    a = score(LABELS, PREDICTIONS, PROVIDERS).apple
    assert a.compared == 4  # u1, u2, p1, p2 (r1 has no prediction, s1 no Apple label)
    assert a.ours_bucket_correct == 3   # u1, u2 (important is still Primary), p1
    assert a.apple_bucket_correct == 2  # u1, p1
    assert (a.urgent, a.urgent_ours_caught, a.urgent_apple_primary) == (2, 1, 1)


def test_apple_comparison_skips_gmail():
    a = score(LABELS, PREDICTIONS, {k: "gmail" for k in LABELS}).apple
    assert a.compared == 0


def test_summary_has_no_email_details():
    text = "\n".join(summary_lines(score(LABELS, PREDICTIONS, PROVIDERS), "test"))
    assert "Missed urgent: 1" in text
    assert "subject" not in text and "@" not in text


def test_report_and_predictions_files(tmp_path):
    path = tmp_path / "predictions-test.jsonl"
    write_predictions(PREDICTIONS, path)
    assert load_predictions(path) == PREDICTIONS
    s = score(LABELS, PREDICTIONS, PROVIDERS)
    report = tmp_path / "report.md"
    write_report(s, "test", LABELS, PREDICTIONS, report)
    text = report.read_text(encoding="utf-8")
    assert "## Missed urgent (1)" in text and "subject u2" in text
    assert "urgent → important: 1" in text


def test_baseline_rules():
    cfg = make_cfg()

    def cat(headers: str) -> str:
        return baseline_category(extract_facts(headers.encode(), account_id="t", provider="icloud",
                                               personal=cfg.personal))

    assert cat("From: Example State <a@example.edu>\r\n\r\n") == "urgent"
    assert cat("From: Example State <a@example.edu>\r\nList-Unsubscribe: <x>\r\n\r\n") == "promo"
    assert cat("From: Example State University <a@fake.example>\r\n\r\n") == "suspicious"
    assert cat("From: Friend <f@x.example>\r\n\r\n") == "personal"
