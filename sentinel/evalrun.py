"""Run the Claude classifier over the test set: `python -m sentinel eval classify`.

Predictions are appended to eval/data/predictions-<name>.jsonl as each email finishes,
so an interrupted run picks up where it stopped. That file holds the model's reasons and
summaries, so it stays in gitignored eval/data/. The terminal gets counts only.
"""

from __future__ import annotations

import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

import anthropic

from .classifier import Classifier, ClassificationError
from .config import Config, credentials_for
from .evalset import EvalMessage
from .prefilter import extract_facts

# Rough per-email cost, for the estimate printed before a run.
EST_STAGE1 = 0.0007   # fast model, every email
EST_STAGE2 = 0.06     # careful model with thinking, escalated emails only
EST_ESCALATED_SHARE = (0.1, 0.35)


def estimate(n: int) -> tuple[float, float]:
    low, high = EST_ESCALATED_SHARE
    return n * (EST_STAGE1 + low * EST_STAGE2), n * (EST_STAGE1 + high * EST_STAGE2)


def done_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    keys = set()
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                keys.add(json.loads(line)["key"])
            except (ValueError, KeyError):
                continue  # a line cut off by an interrupted run
    return keys


def classify_messages(
    cfg: Config,
    messages: dict[str, EvalMessage],
    keys: list[str],
    out_path: Path,
    classifier: Classifier,
    workers: int = 4,
    progress: Callable[[str], None] = print,
) -> Counter:
    """Classify `keys` not already in out_path. Returns outcome counts."""
    my_addresses = {a.id: [c.user] if (c := credentials_for(a)) else [] for a in cfg.accounts}
    finished = done_keys(out_path)
    todo = [k for k in keys if k not in finished]
    counts: Counter = Counter(skipped_already_done=len(keys) - len(todo))
    lock = threading.Lock()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    def work(key: str) -> dict:
        m = messages[key]
        facts = extract_facts(
            m.header_bytes(), account_id=m.account, provider=m.provider,
            personal=cfg.personal, my_addresses=my_addresses.get(m.account, []),
        )
        r = classifier.classify(facts, m.folder, m.body)
        return {
            "key": key,
            "category": r.final.category,
            "stage1": r.stage1.category if r.stage1 else None,
            "escalated": r.escalation_reasons,
            "guard": r.guard,
            "stage2_failed": r.stage2_failed,
            "written_by_person": r.final.written_by_person,
            "action_needed": r.final.action_needed,
            "reason": r.final.reason,
            "summary": r.final.one_line_summary,
        }

    with out_path.open("a", encoding="utf-8") as out, ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(work, k): k for k in todo}
        for n, future in enumerate(as_completed(futures), 1):
            try:
                record = future.result()
            except anthropic.AuthenticationError:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except ClassificationError:
                counts["no usable answer"] += 1
            except anthropic.APIError as exc:
                counts[f"API error ({type(exc).__name__})"] += 1
            else:
                with lock:
                    out.write(json.dumps(record) + "\n")
                    out.flush()
                counts["classified"] += 1
                counts[f"category {record['category']}"] += 1
                counts["escalated to stage 2"] += bool(record["escalated"])
                counts["guard changed urgent to suspicious"] += bool(record["guard"])
            if n % 25 == 0 or n == len(todo):
                progress(f"  {n}/{len(todo)} done")
    return counts
