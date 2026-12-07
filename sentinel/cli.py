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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sentinel", description="Mail Sentinel")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="log in read-only and print mail counts per account")
    survey = sub.add_parser("survey", help="run the header pre-filter on recent mail (counts only)")
    survey.add_argument("--limit", type=int, default=50, help="messages per folder (default 50)")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.command == "check":
        return cmd_check(cfg)
    if args.command == "survey":
        return cmd_survey(cfg, args.limit)
    return 2


if __name__ == "__main__":
    sys.exit(main())
