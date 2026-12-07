"""Command line: `python -m sentinel check`.

Output is counts only (no subjects, senders or addresses) because GitHub Actions logs
in a public repo are public.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Config, credentials_for, load_config
from .mailbox import FolderCounts, connect, count_folder, resolve_folder
from .safe_log import describe_error

ROW = "{:<16} {:<7} {:>7} {:>7} {:>12} {:>5}"


def _row(account_id: str, c: FolderCounts) -> str:
    return ROW.format(account_id, c.folder.title(), c.total, c.unread, c.last_7_days, c.new)


def cmd_check(cfg: Config) -> int:
    """Log in to every account read-only and print mail counts. Exit 1 if any failed."""
    today = datetime.now(ZoneInfo(cfg.timezone)).date()
    print(f"Read-only check. New = received since {cfg.process_since}, not yet processed.\n")
    print(ROW.format("Account", "Folder", "Total", "Unread", "Last 7 days", "New"))

    failures = 0
    for account in cfg.accounts:
        if account.auth != "app_password":
            print(f"{account.id:<16} skipped: {account.auth} sign-in isn't built yet")
            failures += 1
            continue

        creds = credentials_for(account)
        if creds is None:
            p = account.env_prefix
            print(f"{account.id:<16} skipped: fill in {p}_USER and {p}_APP_PASSWORD in .env")
            failures += 1
            continue

        try:
            client = connect(account, creds)
        except Exception as exc:
            print(f"{account.id:<16} login failed: {describe_error(exc)}")
            failures += 1
            continue

        try:
            for which in cfg.folders:
                folder_name = resolve_folder(client, which)
                if folder_name is None:
                    print(f"{account.id:<16} {which.title():<7} folder not found")
                    continue
                counts = count_folder(
                    client, account, folder_name, which, cfg.process_since, today
                )
                print(_row(account.id, counts))
        except Exception as exc:
            print(f"{account.id:<16} error: {describe_error(exc)}")
            failures += 1
        finally:
            try:
                client.logout()
            except Exception:
                pass

    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sentinel", description="Mail Sentinel")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="log in read-only and print mail counts per account")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.command == "check":
        return cmd_check(cfg)
    return 2


if __name__ == "__main__":
    sys.exit(main())
