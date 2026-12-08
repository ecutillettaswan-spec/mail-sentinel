"""Copy your .env values and personal.yaml into this repo's GitHub Secrets.

Run it yourself from the project folder:  .\\scripts\\upload-secrets.ps1
It prints only the NAMES it set, never the values. Re-run it after changing .env or
personal.yaml.

Each value goes to the GitHub CLI on standard input, never on the command line, so quote
marks, spaces and line breaks arrive exactly as written (Windows PowerShell mangles quotes
in command-line arguments) and values never show up in the process list.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
NAMES = (
    "ICLOUD_USER", "ICLOUD_APP_PASSWORD",
    "GMAIL_PERSONAL_USER", "GMAIL_PERSONAL_APP_PASSWORD",
    "GMAIL_SCHOOL_USER", "GMAIL_SCHOOL_APP_PASSWORD",
    "ANTHROPIC_API_KEY", "PUSHOVER_USER_KEY", "PUSHOVER_APP_TOKEN", "DIGEST_TO",
)
GH_FALLBACK = Path(r"C:\Program Files\GitHub CLI\gh.exe")


def find_gh() -> str | None:
    return shutil.which("gh") or (str(GH_FALLBACK) if GH_FALLBACK.exists() else None)


def set_secret(gh: str, name: str, value: str, run=subprocess.run) -> bool:
    result = run([gh, "secret", "set", name], input=value.encode("utf-8"),
                 cwd=ROOT, capture_output=True)
    if result.returncode != 0:
        print(f"FAILED to set {name} (gh exit code {result.returncode}). Is `gh auth status` logged in?")
        return False
    print(f"set {name}")
    return True


def upload(root: Path, gh: str, run=subprocess.run) -> int:
    env_file = root / ".env"
    if not env_file.exists():
        print("No .env here. Run this from the project folder.")
        return 1
    values = dotenv_values(env_file)
    ok = True
    for name in NAMES:
        value = (values.get(name) or "").strip()
        if not value:
            print(f"skipped {name} (empty in .env)")
            continue
        ok &= set_secret(gh, name, value, run)
    personal = root / "personal.yaml"
    if personal.exists():
        ok &= set_secret(gh, "PERSONAL_CONFIG", personal.read_text(encoding="utf-8"), run)
        if ok:
            print("  (PERSONAL_CONFIG is your personal.yaml)")
    print()
    if not ok:
        print("Some secrets were not set; fix the problem above and run this again.")
        return 1
    print("Done. To switch the schedule on:   gh variable set SENTINEL_LIVE --body true")
    print("To switch it off again:            gh variable set SENTINEL_LIVE --body false")
    return 0


def main() -> int:
    gh = find_gh()
    if not gh:
        print("GitHub CLI (gh) not found. Install it: winget install GitHub.cli")
        return 1
    return upload(ROOT, gh)


if __name__ == "__main__":
    sys.exit(main())
