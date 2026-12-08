"""Command line: `python -m sentinel check` / `python -m sentinel survey`.

Output is counts only (no subjects, senders or addresses) because GitHub Actions logs
in a public repo are public.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime
from typing import Iterator
from zoneinfo import ZoneInfo

from imapclient import IMAPClient

from .config import Account, Config, Credentials, credentials_for, load_config
from .mailbox import (
    FolderCounts,
    connect,
    count_folder,
    fetch_headers,
    recent_ids,
    resolve_folder,
)
from .prefilter import extract_facts
from .safe_log import describe_error

CHECK_ROW = "{:<16} {:<7} {:>7} {:>7} {:>12} {:>5}"
SURVEY_ROW = "{:<16} {:<7} {:>7} {:>9} {:>9} {:>9} {:>5} {:>8} {:>8}"


class Logins:
    """Log in to each account in turn; print why any account was skipped or failed."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.failures = 0

    def fail(self, account: Account, message: str) -> None:
        print(f"{account.id:<16} {message}")
        self.failures += 1

    def __iter__(self) -> Iterator[tuple[Account, Credentials, IMAPClient]]:
        for account in self.cfg.accounts:
            if account.auth != "app_password":
                self.fail(account, f"skipped: {account.auth} sign-in isn't built yet")
                continue
            creds = credentials_for(account)
            if creds is None:
                p = account.env_prefix
                self.fail(account, f"skipped: fill in {p}_USER and {p}_APP_PASSWORD in .env")
                continue
            try:
                client = connect(account, creds)
            except Exception as exc:
                self.fail(account, f"login failed: {describe_error(exc)}")
                continue
            try:
                yield account, creds, client  # caller catches its own errors per account
            finally:
                try:
                    client.logout()
                except Exception:
                    pass


def _folders(cfg: Config, client: IMAPClient, account: Account) -> Iterator[tuple[str, str]]:
    for which in cfg.folders:
        name = resolve_folder(client, which)
        if name is None:
            print(f"{account.id:<16} {which.title():<7} folder not found")
            continue
        yield which, name


def cmd_check(cfg: Config) -> int:
    """Log in to every account read-only and print mail counts. Exit 1 if any failed."""
    today = datetime.now(ZoneInfo(cfg.timezone)).date()
    print(f"Read-only check. New = received since {cfg.process_since}, not yet processed.\n")
    print(CHECK_ROW.format("Account", "Folder", "Total", "Unread", "Last 7 days", "New"))
    logins = Logins(cfg)
    for account, _creds, client in logins:
        try:
            for which, name in _folders(cfg, client, account):
                c: FolderCounts = count_folder(
                    client, account, name, which, cfg.process_since, today
                )
                print(CHECK_ROW.format(
                    account.id, which.title(), c.total, c.unread, c.last_7_days, c.new
                ))
        except Exception as exc:
            logins.fail(account, f"error: {describe_error(exc)}")
    return 1 if logins.failures else 0


def cmd_survey(cfg: Config, limit: int) -> int:
    """Run the header pre-filter on recent mail and print totals only."""
    print(f"Pre-filter on the newest {limit} messages per folder (read-only, counts only).\n")
    print(SURVEY_ROW.format(
        "Account", "Folder", "Checked", "Auth pass", "Auth fail", "Auth ?", "Bulk",
        "College", "Warnings",
    ))
    logins = Logins(cfg)
    for account, creds, client in logins:
        try:
            for which, name in _folders(cfg, client, account):
                client.select_folder(name, readonly=True)
                headers = fetch_headers(client, recent_ids(client, limit))
                tally: Counter = Counter()
                for raw in headers.values():
                    facts = extract_facts(
                        raw,
                        account_id=account.id,
                        provider=account.provider,
                        personal=cfg.personal,
                        my_addresses=[creds.user],
                    )
                    tally[facts.auth.verdict] += 1
                    tally["bulk"] += bool(facts.bulk_signals)
                    tally["college"] += bool(
                        facts.sender_match and facts.sender_match.kind != "vip"
                    )
                    tally["warnings"] += bool(facts.warnings)
                print(SURVEY_ROW.format(
                    account.id, which.title(), len(headers), tally["pass"], tally["fail"],
                    tally["unknown"], tally["bulk"], tally["college"], tally["warnings"],
                ))
        except Exception as exc:
            logins.fail(account, f"error: {describe_error(exc)}")
    return 1 if logins.failures else 0


PULL_ROW = "{:<16} {:<7} {:>7} {:>7} {:>8} {:>8} {:>5}"


def cmd_eval_pull(cfg: Config) -> int:
    """Copy the test set to eval/data/ (read-only on the server). Prints counts only."""
    from . import evalset

    today = datetime.now(ZoneInfo(cfg.timezone)).date()
    messages = evalset.load_messages()
    print("Pulling the test set read-only into eval/data/ (stays on this computer).\n")
    print(PULL_ROW.format("Account", "Folder", "Picked", "Recent", "College", "Flagged", "New"))
    logins = Logins(cfg)
    for account, _creds, client in logins:
        try:
            for which, name in _folders(cfg, client, account):
                new, c = evalset.pull_folder(client, account, which, name, cfg, messages, today)
                messages.update((m.key, m) for m in new)
                print(PULL_ROW.format(
                    account.id, which.title(), c["picked"], c["recent"], c["college"],
                    c["flagged"], c["new"],
                ))
        except Exception as exc:
            logins.fail(account, f"error: {describe_error(exc)}")
        evalset.save_messages(messages)  # after each account, so a crash keeps progress

    rows = evalset.merge_labels(messages, evalset.load_labels())
    try:
        evalset.save_labels(rows)
    except PermissionError:
        print("\nlabels.csv is open in another program (Excel?). Close it and run this again.")
        return 1
    labeled = sum(evalset.labeled_category(r) is not None for r in rows.values())
    print(f"\nTest set: {len(messages)} emails, {labeled} labeled.")
    print("Next: python -m sentinel eval label")
    return 1 if logins.failures else 0


def cmd_eval_score(cfg: Config, path, name: str | None = None) -> int:
    from . import evalset, scoring

    name = name or path.stem.removeprefix("predictions-")
    labels = evalset.load_labels()
    if not any(evalset.labeled_category(r) for r in labels.values()):
        print("Nothing labeled yet. Run: python -m sentinel eval label")
        return 1
    predictions = scoring.load_predictions(path)
    providers = {k: m.provider for k, m in evalset.load_messages().items()}
    result = scoring.score(labels, predictions, providers)
    print("\n".join(scoring.summary_lines(result, name)))
    report = scoring.default_paths(name)[1]
    scoring.write_report(result, name, labels, predictions, report)
    print(f"\nDetails (names emails; stays on this computer): eval/data/{report.name}")
    return 1 if result.missed_urgent else 0


def cmd_eval_classify(cfg: Config, name: str, include_all: bool, limit: int | None, workers: int) -> int:
    """Run the Claude classifier on the test set, then score it. Costs real money."""
    import anthropic

    from . import evalset, evalrun, scoring
    from .classifier import Classifier

    messages = evalset.load_messages()
    if not messages:
        print("No test set yet. Run: python -m sentinel eval pull")
        return 1
    labels = evalset.load_labels()
    if include_all:
        keys = list(messages)
    else:
        keys = [k for k in messages if evalset.labeled_category(labels.get(k, {}))]
        if not keys:
            print("Nothing labeled yet, so nothing to score. Label first (python -m sentinel eval label),")
            print("or add --all to classify the whole test set anyway.")
            return 1
    keys = keys[:limit] if limit else keys

    classifier = Classifier(cfg)
    problem = classifier.check()
    if problem:
        print(problem)
        return 1

    path = scoring.default_paths(name)[0]
    todo = len(keys) - len(evalrun.done_keys(path) & set(keys))
    low, high = evalrun.estimate(todo)
    print(f"Classifying {todo} emails with {cfg.models.fast} -> {cfg.models.careful} "
          f"(roughly ${low:.2f}-${high:.2f}).")
    try:
        counts = evalrun.classify_messages(cfg, messages, keys, path, classifier, workers=workers)
    except anthropic.AuthenticationError:
        print("\nAnthropic rejected the API key in .env. Check it at console.anthropic.com.")
        return 1

    print()
    for key, n in sorted(counts.items()):
        if n:
            print(f"{key:<38} {n:>5}")
    usage = classifier.usage
    for model in usage.calls:
        print(f"{model:<24} calls {usage.calls[model]:>5}  tokens in {usage.input_tokens[model]:>9,}"
              f"  out {usage.output_tokens[model]:>8,}")
    cost = usage.cost()
    if cost is not None:
        print(f"Estimated cost of this run: ${cost:.2f}")
    print()
    if any(evalset.labeled_category(r) for r in labels.values()):
        return cmd_eval_score(cfg, path, name)
    return 0


def cmd_eval_baseline(cfg: Config) -> int:
    from . import evalset, scoring

    messages = evalset.load_messages()
    if not messages:
        print("No test set yet. Run: python -m sentinel eval pull")
        return 1
    path = scoring.default_paths("baseline")[0]
    scoring.write_predictions(scoring.baseline_predictions(messages, cfg), path)
    return cmd_eval_score(cfg, path, "baseline")


RUN_ROW = "{:<16} {:<6} {:>4} {:>7} {:>5} {:>9} {:>6} {:>7} {:>6} {:>9}"
FILED = ("personal", "school", "work", "receipts", "promo", "junk")


def cmd_run(cfg: Config, live: bool, limit: int | None, show: bool) -> int:
    """Process new mail: classify, alert, tag, sort. Dry run unless live."""
    import os

    from .alerts import pushover_from_env
    from .classifier import Classifier
    from .pipeline import process_folder

    if show and os.environ.get("GITHUB_ACTIONS"):
        print("--show prints email summaries, so it only works on your own computer.")
        return 2
    classifier = Classifier(cfg)
    problem = classifier.check()
    if problem:
        print(problem)
        return 1
    pushover = pushover_from_env(dict(os.environ))
    if live and pushover is None:
        print("Note: Pushover isn't set up, so urgent/suspicious emails will wait (untagged)"
              " until it is.")

    print("LIVE: alerting, tagging and moving." if live else
          "DRY RUN: nothing is sent, tagged or moved. Add --live to act.")
    print(f"New = received since {cfg.process_since} and not yet processed.\n")
    if not live:
        print("(Alert and Move columns show what WOULD happen.)")
    print(RUN_ROW.format("Account", "Folder", "New", "Urgent", "Fake?", "Important", "Filed",
                         "Alert", "Move", "Problems"))
    logins = Logins(cfg)
    problems = 0
    for account, creds, client in logins:
        try:
            for which, name in _folders(cfg, client, account):
                c = process_folder(client, account, creds.user, which, name, cfg, classifier, live,
                                   pushover, limit=limit, show=print if show else None)
                known = {"new", "alert", "move", "urgent", "suspicious", "important", *FILED}
                issues = {k: n for k, n in c.items() if k not in known and n}
                problems += sum(issues.values())
                print(RUN_ROW.format(
                    account.id, which.title(), c["new"], c["urgent"], c["suspicious"],
                    c["important"], sum(c[k] for k in FILED), c["alert"], c["move"],
                    sum(issues.values()),
                ))
                for issue, n in issues.items():
                    print(f"    {n} x {issue}")
        except Exception as exc:
            logins.fail(account, f"error: {describe_error(exc)}")
    cost = classifier.usage.cost()
    if cost is not None and classifier.usage.calls:
        print(f"\nClaude cost of this run: about ${cost:.2f}")
    return 1 if logins.failures or problems else 0


def cmd_digest(cfg: Config, live: bool, if_due: bool = False) -> int:
    """Email yourself the important emails not yet digested. Dry run unless live."""
    import os

    from . import digest

    zone = ZoneInfo(cfg.timezone)
    if if_due and not digest.is_due(datetime.now(zone), cfg.digest.times):
        print(f"Not digest time yet ({', '.join(cfg.digest.times)} {cfg.timezone}); skipping.")
        return 0
    sender_account = next((a for a in cfg.accounts if a.id == cfg.digest.send_from), None)
    sender = credentials_for(sender_account) if sender_account else None
    if sender is None:
        print(f"digest.send_from ({cfg.digest.send_from}) needs its login in .env.")
        return 1
    to = os.environ.get("DIGEST_TO", "").strip() or sender.user
    try:
        digest.check_recipient(to, [c.user for a in cfg.accounts if (c := credentials_for(a))])
    except digest.DigestError as exc:
        print(exc)
        return 1

    today = datetime.now(zone).date()
    items, found = [], {}
    logins = Logins(cfg)
    for account, _creds, client in logins:
        try:
            info = client.select_folder("INBOX", readonly=True)
            got = digest.pending_items(client, account, today)
            items += got
            found[account.id] = (int(info.get(b"UIDVALIDITY", 0)), [i.uid for i in got])
            print(f"{account.id:<16} {len(got):>3} important for the digest")
        except Exception as exc:
            logins.fail(account, f"error: {describe_error(exc)}")

    if not items:
        print("Nothing new for the digest, so nothing was sent.")
        return 1 if logins.failures else 0
    if not live:
        print(f"DRY RUN: would email a digest of {len(items)} to your own address. Add --live to send.")
        return 1 if logins.failures else 0

    try:
        digest.send(digest.compose(items, sender.user, to, cfg.timezone, datetime.now(zone)),
                    sender_account.provider, sender.user, sender.password)
    except digest.DigestError as exc:
        print(exc)
        return 1
    print(f"Digest of {len(items)} sent to your own address.")

    # Tag what was sent, so the next digest doesn't repeat it.
    for account, _creds, client in Logins(cfg):
        uidvalidity, uids = found.get(account.id, (0, []))
        if not uids:
            continue
        try:
            info = client.select_folder("INBOX", readonly=False)
            if int(info.get(b"UIDVALIDITY", 0)) != uidvalidity:
                print(f"{account.id}: mailbox changed since reading; not tagging (may repeat)")
                continue
            digest.mark_digested(client, account.provider, uids)
        except Exception as exc:
            print(f"{account.id}: couldn't tag digested emails ({describe_error(exc)}); they may repeat")
    return 1 if logins.failures else 0


def cmd_alert_test(live: bool) -> int:
    """Send one test push so you can check Pushover is set up."""
    import os

    from .alerts import AlertError, build_alert, pushover_from_env

    alert = build_alert("urgent", "Test", "Mail Sentinel test alert. If you see this, alerts work.")
    if not live:
        print("Dry run: would send one emergency test alert to your phone. Add --live to send it.")
        return 0
    pushover = pushover_from_env(dict(os.environ))
    if pushover is None:
        print("Add PUSHOVER_USER_KEY and PUSHOVER_APP_TOKEN to .env first (see README).")
        return 1
    try:
        pushover.send(alert)
    except AlertError as exc:
        print(exc)
        return 1
    print("Sent. It repeats every minute until you acknowledge it in the Pushover app.")
    return 0


def main(argv: list[str] | None = None) -> int:
    from pathlib import Path

    parser = argparse.ArgumentParser(prog="sentinel", description="Mail Sentinel")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="log in read-only and print mail counts per account")
    survey = sub.add_parser("survey", help="run the header pre-filter on recent mail (counts only)")
    survey.add_argument("--limit", type=int, default=50, help="messages per folder (default 50)")

    run = sub.add_parser("run", help="process new mail: classify, alert, sort (dry run unless --live)")
    run.add_argument("--live", action="store_true", help="actually alert, tag and move")
    run.add_argument("--limit", type=int, help="at most N new emails per folder")
    run.add_argument("--show", action="store_true",
                     help="print each email's category and summary (your computer only)")

    dg = sub.add_parser("digest", help="email yourself the important emails (dry run unless --live)")
    dg.add_argument("--live", action="store_true", help="actually send it")
    dg.add_argument("--if-due", action="store_true",
                    help="only if a digest time (config digest.times) passed in the last hour")

    at = sub.add_parser("alert-test", help="send one test push to your phone (dry run unless --live)")
    at.add_argument("--live", action="store_true", help="actually send it")

    ev = sub.add_parser("eval", help="accuracy test set: pull, label, score")
    ev_sub = ev.add_subparsers(dest="eval_command", required=True)
    ev_sub.add_parser("pull", help="copy the test set to eval/data/ (read-only)")
    label = ev_sub.add_parser("label", help="open the labeling page")
    label.add_argument("--port", type=int, default=8765)
    label.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    label.add_argument("--compare", metavar="NAME",
                       help="review emails where predictions-NAME.jsonl disagrees with your labels")
    ev_sub.add_parser("baseline", help="score the rules-only baseline")
    cl = ev_sub.add_parser("classify", help="run the Claude classifier on the test set (costs money)")
    cl.add_argument("--name", default="claude", help="name for the predictions/report files")
    cl.add_argument("--all", action="store_true", help="include unlabeled emails too")
    cl.add_argument("--limit", type=int, help="only the first N emails (a cheap smoke test)")
    cl.add_argument("--workers", type=int, default=4, help="parallel requests (default 4)")
    sc = ev_sub.add_parser("score", help="score a predictions file against your labels")
    sc.add_argument("predictions", type=Path, help="JSON lines file of {key, category}")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.command == "check":
        return cmd_check(cfg)
    if args.command == "survey":
        return cmd_survey(cfg, args.limit)
    if args.command == "alert-test":
        return cmd_alert_test(args.live)
    if args.command == "run":
        return cmd_run(cfg, args.live, args.limit, args.show)
    if args.command == "digest":
        return cmd_digest(cfg, args.live, args.if_due)
    if args.command == "eval":
        if args.eval_command == "pull":
            return cmd_eval_pull(cfg)
        if args.eval_command == "label":
            from .labeler import serve

            return serve(cfg, port=args.port, open_browser=not args.no_browser, compare=args.compare)
        if args.eval_command == "baseline":
            return cmd_eval_baseline(cfg)
        if args.eval_command == "classify":
            return cmd_eval_classify(cfg, args.name, args.all, args.limit, args.workers)
        if args.eval_command == "score":
            return cmd_eval_score(cfg, args.predictions)
    return 2


if __name__ == "__main__":
    sys.exit(main())
