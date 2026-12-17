# Mail Sentinel

Watches three inboxes (iCloud, the priority, plus personal and school Gmail), has Claude
read each new email with real judgment, and sends a phone alert when something truly needs
attention. Full spec: [CLAUDE.md](CLAUDE.md).

**Status (2026-12-16): alerts only.** Live on GitHub Actions since 2026-12-07; scaled down
on 2026-12-16 to just phone alerts for urgent mail (and "possible fake" warnings), at a
target of about $3/month in Claude API cost. Sorting into folders/labels and the digest
email are built but switched off (`sorting` in `config.yaml`; the digest workflow was
removed). Accuracy (v5, 470 labeled emails): 36/36 urgent caught, 1 false alarm.

## How classification works

1. **Stage 1:** Claude Haiku 5.5 (fast, about 0.08¢ an email) reads the pre-filter's facts
   plus the start of the email and picks a category, as strict JSON checked against a schema.
2. **Stage 2:** Claude Opus 5.5 (about 3¢ an email) takes a second look with the full email
   only where an alert is at stake: stage 1 says urgent/suspicious, **or** calls mail from
   an applied college or application platform important, **or** the pre-filter raised a
   warning. Its answer is final. (Replaying the v5 test: second looks drop from 37% of
   email to 12%, still 36/36 urgent caught.)
3. **Guard (code):** an "urgent" email whose sender fails authentication, or whose From
   name claims someone the address isn't, becomes `suspicious`. A fake can't page you.

Bad JSON or a declined request is retried once. Models and effort levels are in
`config.yaml`; the prompt is in `sentinel/prompt.py`. Your own rules (`preferences`) and
labeled examples from your mail (`examples`) go in `personal.yaml`, which is gitignored,
and are added to the prompt at runtime.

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

Claude API key: console.anthropic.com → add prepaid credits → set a monthly spend limit
→ API Keys → Create Key. Put it in `.env` as `ANTHROPIC_API_KEY`. (The API is billed
separately from a Claude.ai subscription.)

Phone alerts: install the Pushover app and create an account (pushover.net). Copy your
**user key** from the dashboard, then Create an Application/API Token named "Mail
Sentinel" and copy its **API token**. Put them in `.env` as `PUSHOVER_USER_KEY` and
`PUSHOVER_APP_TOKEN`, then test:

```powershell
.\.venv\Scripts\python -m sentinel alert-test --live
```

Urgent and suspicious alerts are ordinary pushes: one banner with sound, following your
phone's notification settings and any Pushover quiet hours. Nothing repeats or needs
acknowledging; with the 15-minute schedule you see urgent mail within about half an hour.
Suspicious ones read "Possible fake: …".

## Use

```powershell
.\.venv\Scripts\python -m sentinel run           # DRY RUN: classify new mail, report what it would do
.\.venv\Scripts\python -m sentinel run --show    # same, plus each email's category + summary (local only)
.\.venv\Scripts\python -m sentinel run --live    # really alert, tag and sort
.\.venv\Scripts\python -m sentinel digest        # DRY RUN: how many important emails the digest would list
.\.venv\Scripts\python -m sentinel digest --live # email yourself the digest (only ever to your own address)
.\.venv\Scripts\python -m sentinel check   # log in read-only, print counts per folder
.\.venv\Scripts\python -m sentinel survey --limit 200   # pre-filter recent mail, totals only
.\.venv\Scripts\python -m pytest -q        # run tests
```

## What `run --live` does to your mail

Only new mail (received on/after `process_since`, not yet tagged) is touched, in this
order: alert → tag → move. Nothing is ever deleted or marked read.

**Right now (alerts-only):** each checked email only gets the processed marker (`$AISorted`
on iCloud, invisible; the `AI/Processed` label on Gmail) so it's never checked, or paid
for, twice. Nothing moves. The table below is what happens with sorting switched on.

| | iCloud | Gmail |
|---|---|---|
| Tag | keywords `$AISorted` + `$AI<Category>` (invisible) | labels `AI/Processed` + `AI/<Category>` |
| Promo, junk, receipts, school | moved to `AI/Promo`, `AI/Junk`, `AI/Receipts`, `AI/School` | archived (still in All Mail) |
| Urgent, important, suspicious | stay in the Inbox | stay in the Inbox |
| Real mail found in Junk | moved back to the Inbox | moved back to the Inbox |

If an alert can't be sent, or Claude can't classify an email, that email is left untagged
and retried on the next run. Folders and rules: `sorting` in `config.yaml`.

iCloud's server has no one-step MOVE, so a move there is the two steps MOVE stands for:
copy the email into the folder, and once iCloud confirms the copy, remove that one email
(UID EXPUNGE of just its UID) from where it was. If the copy fails nothing is removed and
the next run tries again; each run first files any iCloud email that was sorted but not yet
moved. Filed email gets the keyword `$AIMoved`, so if you move one back to the Inbox it
stays there.

## Going live on GitHub Actions

Three workflows live in `.github/workflows/`:

| Workflow | When | What |
|---|---|---|
| Mail Sentinel | every 15 min, in theory | `run --live` |
| Keep alive | 1st of each month | tiny commit so GitHub keeps the schedule on |
| Tests | every push | `pytest` (no secrets) |

GitHub starts scheduled jobs late or not at all when it's busy: from 2026-12-07 to 12-16
the "every 15 min" job actually ran about twice a day, so an alert can arrive hours after
the email. (A free outside timer calling `workflow_dispatch` every 15 minutes would fix
that; not set up.)

The first two are **off** until you flip a switch. To go live:

1. Set `process_since` in `config.yaml` to today, so only mail from now on is handled.
2. Copy your secrets to GitHub (prints names only, never values):
   ```powershell
   .\scripts\upload-secrets.ps1
   ```
3. Flip the switch:
   ```powershell
   gh variable set SENTINEL_LIVE --body true
   ```

Turn it off any time with `gh variable set SENTINEL_LIVE --body false`. Logs in this
public repo show counts only. Re-run `upload-secrets.ps1` after changing `.env` or
`personal.yaml`.

## Accuracy test (before trusting it)

```powershell
.\.venv\Scripts\python -m sentinel eval pull       # copy recent mail to eval/data/ (read-only)
.\.venv\Scripts\python -m sentinel eval label      # labeling page: press 1-9 per email
.\.venv\Scripts\python -m sentinel eval baseline   # score a rules-only baseline
.\.venv\Scripts\python -m sentinel eval classify --limit 10   # Claude on 10 labeled emails
.\.venv\Scripts\python -m sentinel eval classify   # Claude on every labeled email, then score
.\.venv\Scripts\python -m sentinel eval score eval/data/predictions-<name>.jsonl
```

`eval classify` needs `ANTHROPIC_API_KEY` in `.env`, costs money (it prints an estimate
first; a full run on ~470 emails is roughly $3–10, mostly stage 2), and resumes where it
stopped if interrupted. Use `--name` to keep runs apart when comparing prompt changes.

`eval pull` takes the newest mail per account, Junk, recent mail from your applied
colleges, and anything you've flagged/starred (flag tricky emails to add them). Sizes
are in `config.yaml` under `eval`. Everything in `eval/data/` is gitignored. Scores print
numbers only; the report that names emails is written to `eval/data/report-<name>.md`.
The key numbers: **missed urgent** (target 0) and **false urgent** (target: very few).

## Privacy

This repo is public. `.env` (logins) and `personal.yaml` (colleges, VIPs) are gitignored;
in GitHub Actions they come from GitHub Secrets. Output is counts only: no subjects,
senders or addresses.
