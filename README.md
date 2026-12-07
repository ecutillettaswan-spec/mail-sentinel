# Mail Sentinel

Watches three inboxes (iCloud, the priority, plus personal and school Gmail), has Claude classify each new email with real
judgment, sorts it into folders/labels, and alerts on what truly needs attention. Full
spec: [CLAUDE.md](CLAUDE.md).

**Status:** build step 1: read-only connection and mail counts.

## Setup (Windows)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env                    # then fill in logins + app passwords
copy personal.example.yaml personal.yaml  # then fill in colleges + VIPs
```

App passwords (not your normal password):
- **iCloud:** account.apple.com → Sign-In and Security → App-Specific Passwords.
- **Gmail:** turn on 2-Step Verification, then myaccount.google.com/apppasswords.

## Use

```powershell
.\.venv\Scripts\python -m sentinel check   # log in read-only, print counts per folder
.\.venv\Scripts\python -m pytest -q        # run tests
```

## Privacy

This repo is public. `.env` (logins) and `personal.yaml` (colleges, VIPs) are gitignored;
in GitHub Actions they come from GitHub Secrets. Output is counts only: no subjects,
senders or addresses.
