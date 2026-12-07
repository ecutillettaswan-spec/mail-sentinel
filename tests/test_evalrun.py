import json

from helpers import email, make_cfg

from sentinel.classifier import Classification, ClassificationError, Result
from sentinel.evalrun import classify_messages, done_keys, estimate
from sentinel.evalset import EvalMessage
from sentinel.messages import header_bytes

CFG = make_cfg()


class StubClassifier:
    def __init__(self):
        self.seen = []

    def classify(self, facts, folder, body):
        self.seen.append(facts.subject)
        if "boom" in facts.subject:
            raise ClassificationError("no answer")
        c = Classification(category="promo", written_by_person=False, action_needed=None,
                           reason="r", one_line_summary="s")
        return Result(final=c, stage1=c, escalation_reasons=[])


def messages(*subjects):
    out = {}
    for n, subject in enumerate(subjects, 1):
        raw = email("Shop <s@shop.example>", subject)
        key = f"icloud/inbox/7/{n}"
        out[key] = EvalMessage(key=key, account="icloud", provider="icloud", folder="inbox",
                               sources=["recent"], headers=header_bytes(raw).decode("latin-1"), body="hi")
    return out


def test_classify_writes_predictions_and_resumes(tmp_path):
    msgs = messages("one", "two", "boom")
    path = tmp_path / "predictions-test.jsonl"
    stub = StubClassifier()
    counts = classify_messages(CFG, msgs, list(msgs), path, stub, workers=2, progress=lambda _: None)
    assert counts["classified"] == 2 and counts["no usable answer"] == 1
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert {r["category"] for r in records} == {"promo"}
    assert done_keys(path) == {"icloud/inbox/7/1", "icloud/inbox/7/2"}

    stub2 = StubClassifier()
    counts = classify_messages(CFG, msgs, list(msgs), path, stub2, progress=lambda _: None)
    assert stub2.seen == ["boom"]  # only the one that failed is retried
    assert counts["skipped_already_done"] == 2


def test_done_keys_ignores_cut_off_line(tmp_path):
    path = tmp_path / "p.jsonl"
    path.write_text('{"key": "a", "category": "promo"}\n{"key": "b", "categ', encoding="utf-8")
    assert done_keys(path) == {"a"}


def test_estimate_scales():
    low, high = estimate(100)
    assert 0 < low < high < 5
