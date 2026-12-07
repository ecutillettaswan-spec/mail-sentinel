"""Phone alerts through Pushover (build step 5).

- urgent: emergency priority. It repeats until you acknowledge it on the phone.
- suspicious: normal priority, "Possible fake: ...".
Everything else gets no push (important goes in the digest).

Pushover receives the account name and Claude's one-line summary, never the email itself.
Addresses are stripped from the summary as a second safety net.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from .safe_log import redact

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
EMERGENCY = 2         # repeats until acknowledged
EMERGENCY_RETRY = 60  # seconds between repeats (Pushover minimum is 30)
EMERGENCY_EXPIRE = 3600
MAX_TITLE = 250
MAX_MESSAGE = 1024


@dataclass(frozen=True)
class Alert:
    title: str
    message: str
    priority: int

    def form(self) -> dict[str, str]:
        data = {"title": self.title[:MAX_TITLE], "message": self.message[:MAX_MESSAGE],
                "priority": str(self.priority)}
        if self.priority == EMERGENCY:
            data.update(retry=str(EMERGENCY_RETRY), expire=str(EMERGENCY_EXPIRE))
        return data


def build_alert(category: str, account_label: str, summary: str) -> Alert | None:
    """The push for a classified email, or None if this category doesn't push."""
    summary = redact(" ".join(summary.split())) or "(no summary)"
    if category == "urgent":
        return Alert(title=f"URGENT · {account_label}", message=summary, priority=EMERGENCY)
    if category == "suspicious":
        return Alert(title=f"Possible fake · {account_label}", message=f"Possible fake: {summary}",
                     priority=0)
    return None


class AlertError(Exception):
    pass


class Pushover:
    def __init__(self, app_token: str, user_key: str, client: httpx.Client | None = None):
        self.app_token = app_token
        self.user_key = user_key
        self.client = client or httpx.Client(timeout=20)

    def send(self, alert: Alert) -> None:
        data = {"token": self.app_token, "user": self.user_key, **alert.form()}
        try:
            response = self.client.post(PUSHOVER_URL, data=data)
        except httpx.HTTPError as exc:
            raise AlertError(f"couldn't reach Pushover ({type(exc).__name__})") from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or body.get("status") != 1:
            # Pushover's error list names the bad field; it never echoes the token back.
            errors = "; ".join(map(str, body.get("errors", []))) or f"HTTP {response.status_code}"
            raise AlertError(f"Pushover refused the alert: {redact(errors)}")


def pushover_from_env(env: dict[str, str]) -> Pushover | None:
    token = env.get("PUSHOVER_APP_TOKEN", "").strip()
    user = env.get("PUSHOVER_USER_KEY", "").strip()
    return Pushover(token, user) if token and user else None
