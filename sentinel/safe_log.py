"""Make error text safe for public logs: no addresses, plus a plain-language hint."""

from __future__ import annotations

import re

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
MAX_LEN = 200

APP_PASSWORD_HINT = (
    "Google wants an app password: turn on 2-Step Verification, then create one at "
    "myaccount.google.com/apppasswords."
)
BAD_LOGIN_HINT = (
    "Wrong address or app password, or this account doesn't allow app passwords."
)

HINTS = [
    ("application-specific password required", APP_PASSWORD_HINT),
    ("invalid credentials", BAD_LOGIN_HINT),
    ("authenticationfailed", BAD_LOGIN_HINT),
    ("authentication failed", BAD_LOGIN_HINT),
    ("web login required", "Google blocked the sign-in. Open the account in a browser once, then retry."),
    ("timed out", "The mail server didn't answer. Check the internet connection and retry."),
    ("getaddrinfo failed", "Couldn't reach the mail server. Check the internet connection."),
]


def redact(text: str) -> str:
    return EMAIL_RE.sub("<address>", text)


def describe_error(exc: BaseException) -> str:
    message = redact(f"{type(exc).__name__}: {exc}")
    if len(message) > MAX_LEN:
        message = message[: MAX_LEN - 3] + "..."
    lowered = message.lower()
    hint = next((h for needle, h in HINTS if needle in lowered), None)
    return f"{message}\n    -> {hint}" if hint else message
