import shutil
from pathlib import Path

import pytest

from sentinel.config import ROOT, credentials_for, load_config, load_personal

PERSONAL = "applied_colleges:\n  - {name: Example U, domains: [example.edu]}\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    shutil.copy(ROOT / "config.yaml", tmp_path / "config.yaml")
    return tmp_path


def test_loads_accounts_and_personal_file(project: Path):
    (project / "personal.yaml").write_text(PERSONAL, encoding="utf-8")
    cfg = load_config(project)
    assert [a.id for a in cfg.accounts] == ["icloud", "gmail_personal", "gmail_school"]
    assert cfg.accounts[0].host == "imap.mail.me.com"
    assert cfg.accounts[1].host == "imap.gmail.com"
    assert cfg.folders == ["inbox", "junk"]
    assert cfg.personal.applied_colleges[0].domains == ["example.edu"]


def test_personal_falls_back_to_env_secret(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PERSONAL_CONFIG", PERSONAL)
    personal = load_personal(tmp_path / "personal.yaml")  # file doesn't exist
    assert personal.applied_colleges[0].name == "Example U"


def test_personal_empty_when_missing(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PERSONAL_CONFIG", raising=False)
    assert load_personal(tmp_path / "personal.yaml").applied_colleges == []


def test_credentials_strip_spaces_and_require_both(project: Path, monkeypatch):
    cfg = load_config(project)
    gmail = cfg.accounts[1]
    monkeypatch.setenv("GMAIL_PERSONAL_USER", " me@example.com ")
    monkeypatch.setenv("GMAIL_PERSONAL_APP_PASSWORD", "abcd efgh ijkl mnop")
    assert credentials_for(gmail) == ("me@example.com", "abcdefghijklmnop")

    monkeypatch.setenv("GMAIL_PERSONAL_APP_PASSWORD", "")
    assert credentials_for(gmail) is None


def test_apple_password_keeps_dashes(project: Path, monkeypatch):
    icloud = load_config(project).accounts[0]
    monkeypatch.setenv("ICLOUD_USER", "me@example.com")
    monkeypatch.setenv("ICLOUD_APP_PASSWORD", "abcd-efgh-ijkl-mnop")
    assert credentials_for(icloud).password == "abcd-efgh-ijkl-mnop"


def test_public_files_hold_no_personal_data():
    """The repo is public: secrets and personal files must stay ignored."""
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for name in [".env", "personal.yaml", "ListofcollegesIappliedto.txt", "eval/data/"]:
        assert name in ignored
    assert "@" not in (ROOT / "config.yaml").read_text(encoding="utf-8")
