"""Grade a classifier's predictions against your hand labels.

Predictions file: JSON lines, each {"key": ..., "category": ...}. Build step 4's Claude
classifier writes one; `eval baseline` writes a rules-only one to have something to beat.

The terminal gets numbers only. Details that name emails (which urgent ones were
missed, which were false alarms) go to eval/data/report-<name>.md, which is gitignored.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .categories import APPLE_BUCKET, BUCKET, CATEGORIES, TIER
from .config import Config
from .evalset import EVAL_DIR, EvalMessage, labeled_apple, labeled_category
from .prefilter import EmailFacts, extract_facts

ALERTS = {"urgent", "suspicious"}  # categories that push to your phone
# Categories you don't distinguish between (you never look at either folder).
SAME = [{"promo", "junk"}]


def same(a: str, b: str | None) -> bool:
    return a == b or any(a in group and b in group for group in SAME)


@dataclass
class CategoryStats:
    support: int = 0      # labeled this category
    predicted: int = 0    # predicted this category
    correct: int = 0

    @property
    def precision(self) -> float | None:
        return self.correct / self.predicted if self.predicted else None

    @property
    def recall(self) -> float | None:
        return self.correct / self.support if self.support else None


@dataclass
class AppleComparison:
    compared: int = 0
    ours_bucket_correct: int = 0
    apple_bucket_correct: int = 0
    urgent: int = 0
    urgent_ours_caught: int = 0     # we predicted urgent
    urgent_apple_primary: int = 0   # Apple at least put it in Primary


@dataclass
class Score:
    labeled: int = 0
    scored: int = 0
    missing_predictions: int = 0
    correct: int = 0
    per_category: dict[str, CategoryStats] = field(default_factory=dict)
    missed_urgent: list[str] = field(default_factory=list)   # keys
    false_urgent: list[str] = field(default_factory=list)
    missed_suspicious: list[str] = field(default_factory=list)
    confusion: Counter = field(default_factory=Counter)      # (truth, predicted) -> n
    lenient_correct: int = 0     # right category, counting promo and junk as one
    tier_correct: int = 0        # same outcome: alert / digest / file
    tier_confusion: Counter = field(default_factory=Counter)
    apple: AppleComparison = field(default_factory=AppleComparison)

    @property
    def accuracy(self) -> float | None:
        return self.correct / self.scored if self.scored else None

    @property
    def lenient_accuracy(self) -> float | None:
        return self.lenient_correct / self.scored if self.scored else None

    @property
    def tier_accuracy(self) -> float | None:
        return self.tier_correct / self.scored if self.scored else None


def disagrees(label: str | None, predicted: str | None) -> bool:
    """Your label and the prediction would treat the email differently: a different
    outcome (alert / digest / file), or a different kind of alert."""
    if not label or not predicted or label == predicted:
        return False
    tiers = (TIER.get(label), TIER.get(predicted))
    return tiers[0] != tiers[1] or "alert" in tiers


def load_predictions(path: Path) -> dict[str, str]:
    predictions = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                record = json.loads(line)
                predictions[record["key"]] = str(record.get("category", "")).lower()
    return predictions


def score(
    labels: dict[str, dict[str, str]],
    predictions: dict[str, str],
    providers: dict[str, str] | None = None,
) -> Score:
    """providers: key -> "icloud"/"gmail", used for the Apple Mail comparison."""
    providers = providers or {}
    s = Score(per_category={c: CategoryStats() for c in CATEGORIES})
    for key, row in labels.items():
        truth = labeled_category(row)
        if truth is None:
            continue
        s.labeled += 1
        predicted = predictions.get(key)
        if predicted is None:
            s.missing_predictions += 1
            continue
        s.scored += 1
        s.confusion[(truth, predicted)] += 1
        truth_tier, predicted_tier = TIER[truth], TIER.get(predicted, "file")
        s.tier_confusion[(truth_tier, predicted_tier)] += 1
        s.tier_correct += truth_tier == predicted_tier
        s.lenient_correct += same(truth, predicted)
        s.per_category[truth].support += 1
        if predicted in s.per_category:
            s.per_category[predicted].predicted += 1
        if predicted == truth:
            s.correct += 1
            s.per_category[truth].correct += 1
        if truth == "urgent" and predicted != "urgent":
            s.missed_urgent.append(key)
        if predicted == "urgent" and truth != "urgent":
            s.false_urgent.append(key)
        if truth == "suspicious" and predicted not in ALERTS:
            s.missed_suspicious.append(key)

        apple = labeled_apple(row)
        if apple and providers.get(key) == "icloud":
            a = s.apple
            a.compared += 1
            a.ours_bucket_correct += BUCKET.get(predicted) == BUCKET[truth]
            a.apple_bucket_correct += APPLE_BUCKET[apple] == BUCKET[truth]
            if truth == "urgent":
                a.urgent += 1
                a.urgent_ours_caught += predicted == "urgent"
                a.urgent_apple_primary += apple == "primary"
    return s


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{100 * value:.0f}%"


def summary_lines(s: Score, name: str) -> list[str]:
    """Numbers only: safe to print anywhere."""
    lines = [
        f"Predictions: {name}",
        f"Labeled emails: {s.labeled}  (scored {s.scored}, no prediction {s.missing_predictions})",
        f"Accuracy, exact category: {_pct(s.accuracy)}",
        f"Accuracy, promo and junk counted as one: {_pct(s.lenient_accuracy)}",
        f"Accuracy, what happens to it (alert / digest / file): {_pct(s.tier_accuracy)}",
        f"Missed urgent: {len(s.missed_urgent)}   (target 0)",
        f"False urgent:  {len(s.false_urgent)}   (target: very few)",
        f"Missed suspicious: {len(s.missed_suspicious)}",
        "",
        f"{'Category':<11} {'Labeled':>7} {'Predicted':>9} {'Precision':>9} {'Recall':>7}",
    ]
    for cat, c in s.per_category.items():
        if c.support or c.predicted:
            lines.append(
                f"{cat:<11} {c.support:>7} {c.predicted:>9} {_pct(c.precision):>9} {_pct(c.recall):>7}"
            )
    lines += ["", "Outcome mix-ups (labeled → predicted):"]
    mixups = [(t, p, n) for (t, p), n in s.tier_confusion.most_common() if t != p]
    lines += [f"  {t} → {p}: {n}" for t, p, n in mixups] or ["  none"]
    a = s.apple
    if a.compared:
        lines += [
            "",
            f"vs Apple Mail (iCloud emails where you noted Apple's category: {a.compared})",
            f"  Right bucket (Primary / Transactions / low): ours {_pct(a.ours_bucket_correct / a.compared)},"
            f" Apple {_pct(a.apple_bucket_correct / a.compared)}",
        ]
        if a.urgent:
            lines.append(
                f"  Urgent emails: we flagged {a.urgent_ours_caught}/{a.urgent},"
                f" Apple put {a.urgent_apple_primary}/{a.urgent} in Primary"
            )
    return lines


def write_report(
    s: Score,
    name: str,
    labels: dict[str, dict[str, str]],
    predictions: dict[str, str],
    path: Path,
) -> None:
    """Full report naming the emails. Goes to eval/data/ (gitignored); never print it."""

    def listing(title: str, keys: list[str]) -> list[str]:
        out = [f"## {title} ({len(keys)})", ""]
        if not keys:
            return out + ["None.", ""]
        out += ["| Date | From | Subject | Labeled | Predicted |", "|---|---|---|---|---|"]
        for key in keys:
            row = labels[key]
            cells = [row["date"], row["from"], row["subject"], row["category"], predictions.get(key, "")]
            out.append("| " + " | ".join(c.replace("|", "/") for c in cells) + " |")
        return out + [""]

    lines = [f"# Eval report: {name}", "", "```", *summary_lines(s, name), "```", ""]
    lines += listing("Missed urgent", s.missed_urgent)
    lines += listing("False urgent", s.false_urgent)
    lines += listing("Missed suspicious", s.missed_suspicious)
    lines += ["## Confusion (labeled → predicted, mistakes only)", ""]
    for (truth, predicted), n in s.confusion.most_common():
        if truth != predicted:
            lines.append(f"- {truth} → {predicted}: {n}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------ rules-only baseline


def baseline_category(f: EmailFacts) -> str:
    """Deliberately simple rules, as a floor the Claude classifier has to beat."""
    if f.warnings:
        return "suspicious"
    if f.sender_match and f.sender_match.kind == "vip":
        return "urgent"
    if f.sender_match and not f.bulk_signals:
        return "urgent"  # a listed college writing without mass-mail signs
    if f.bulk_signals:
        return "promo"
    return "personal"


def baseline_predictions(messages: dict[str, EvalMessage], cfg: Config) -> dict[str, str]:
    return {
        key: baseline_category(
            extract_facts(m.header_bytes(), account_id=m.account, provider=m.provider, personal=cfg.personal)
        )
        for key, m in messages.items()
    }


def write_predictions(predictions: dict[str, str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for key, category in predictions.items():
            f.write(json.dumps({"key": key, "category": category}) + "\n")


def default_paths(name: str, directory: Path = EVAL_DIR) -> tuple[Path, Path]:
    return directory / f"predictions-{name}.jsonl", directory / f"report-{name}.md"
