"""Load settings: config.yaml (public), personal.yaml (private), .env (secrets)."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Literal, NamedTuple

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel

from .categories import CATEGORIES

ROOT =Path(__file__).resolve().parent.parent

PROVIDER_HOSTS = {
    "icloud": "imap.mail.me.com",
    "gmail": "imap.gmail.com",
}


class Account(BaseModel):
    id: str
    label: str = ""  # shown in alerts, e.g. "iCloud"; defaults to the id
    provider: Literal["icloud", "gmail"]
    auth: Literal["app_password", "oauth"] = "app_password"
    watch_for: list[str] = []

    @property
    def host(self) -> str:
        return PROVIDER_HOSTS[self.provider]

    @property
    def env_prefix(self) -> str:
        return self.id.upper()

    @property
    def display(self) -> str:
        return self.label or self.id


class Org(BaseModel):
    name: str
    domains: list[str]
    aliases: list[str] = []  # short names a sender might use, e.g. "State Tech"


class Vip(BaseModel):
    name: str
    emails: list[str]
    note: str = ""


class Example(BaseModel):
    """A labeled example from your own mail, for the prompt (few-shot). Keep it short and
    leave out addresses: describe the sender, the key facts and what the email says."""

    email: str
    category: Literal[CATEGORIES]  # type: ignore[valid-type]
    why: str = ""


class Personal(BaseModel):
    applied_colleges: list[Org] = []
    application_platforms: list[Org] = []
    vips: list[Vip] = []
    # Your own rules in plain words; they override the general category definitions.
    preferences: str = ""
    examples: list[Example] = []


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Models(BaseModel):
    fast: str = ""
    fast_effort: Effort = "low"
    careful: str = ""
    careful_effort: Effort = "high"


class EvalSettings(BaseModel):
    inbox: dict[str, int] = {}
    junk: int = 25
    college_mail_days: int = 365
    college_mail_max: int = 60
    flagged_max: int = 50
    body_chars: int = 8000


class Sorting(BaseModel):
    icloud_folders: dict[str, str] = {}
    gmail_archive: list[str] = []
    rescue_from_junk: list[str] = []
    tag_categories: bool = True  # also mark the category ($AIPromo / AI/Promo), not just "processed"


class Digest(BaseModel):
    send_from: str = "icloud"
    times: list[str] = ["07:30", "17:30"]


class Config(BaseModel):
    timezone: str
    process_since: date
    folders: list[Literal["inbox", "junk"]]
    models: Models
    accounts: list[Account]
    alerts: dict
    sorting: Sorting = Sorting()
    digest: Digest = Digest()
    eval: EvalSettings = EvalSettings()
    personal: Personal = Personal()


class Credentials(NamedTuple):
    user: str
    password: str


def load_personal(path: Path) -> Personal:
    """personal.yaml locally; the PERSONAL_CONFIG env var (a GitHub Secret) in CI."""
    if path.exists():
        text = path.read_text(encoding="utf-8")
    else:
        text = os.environ.get("PERSONAL_CONFIG", "")
    return Personal.model_validate(yaml.safe_load(text) or {})


def load_config(root: Path = ROOT) -> Config:
    load_dotenv(root / ".env")
    raw = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    raw["personal"] = load_personal(root / "personal.yaml")
    return Config.model_validate(raw)


def credentials_for(account: Account) -> Credentials | None:
    """Login for an account from the environment, or None if either part is missing."""
    user = os.environ.get(f"{account.env_prefix}_USER", "").strip()
    # Google shows app passwords with spaces; they work without them. Apple's use dashes.
    password = "".join(os.environ.get(f"{account.env_prefix}_APP_PASSWORD", "").split())
    if not user or not password:
        return None
    return Credentials(user, password)
