import importlib.util
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "upload_secrets.py"
spec = importlib.util.spec_from_file_location("upload_secrets", SCRIPT)
upload_secrets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upload_secrets)


def fake_gh(returncode=0):
    calls = []

    def run(args, input=None, cwd=None, capture_output=False):
        calls.append((args, input))
        return subprocess.CompletedProcess(args, returncode)

    return run, calls


def test_values_go_on_stdin_never_the_command_line(tmp_path, capsys):
    (tmp_path / ".env").write_text(
        'ICLOUD_USER=me@example.com\nICLOUD_APP_PASSWORD="abcd efgh ijkl mnop"\n'
        "GMAIL_SCHOOL_USER=\nUNRELATED=x\n", encoding="utf-8")
    (tmp_path / "personal.yaml").write_text('preferences: |\n  say "hi" – ok\n', encoding="utf-8")
    run, calls = fake_gh()
    assert upload_secrets.upload(tmp_path, "gh", run) == 0
    sent = {args[-1]: data for args, data in calls}
    assert sent == {
        "ICLOUD_USER": b"me@example.com",
        "ICLOUD_APP_PASSWORD": b"abcd efgh ijkl mnop",  # .env quotes removed, spaces kept
        "PERSONAL_CONFIG": 'preferences: |\n  say "hi" – ok\n'.encode("utf-8"),
    }
    for args, data in calls:
        assert args[:3] == ["gh", "secret", "set"] and len(args) == 4  # name only
    out = capsys.readouterr().out
    assert "skipped GMAIL_SCHOOL_USER" in out and "UNRELATED" not in out
    assert "abcd" not in out and "me@example.com" not in out and 'say "hi"' not in out


def test_failure_is_reported(tmp_path, capsys):
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=sk-test\n", encoding="utf-8")
    run, _ = fake_gh(returncode=1)
    assert upload_secrets.upload(tmp_path, "gh", run) == 1
    out = capsys.readouterr().out
    assert "FAILED to set ANTHROPIC_API_KEY" in out and "sk-test" not in out
