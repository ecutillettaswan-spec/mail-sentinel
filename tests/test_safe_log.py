from sentinel.safe_log import APP_PASSWORD_HINT, BAD_LOGIN_HINT, describe_error, redact


def test_redact_removes_addresses():
    text = "login failed for someone.name+tag@student.school.org at 3pm"
    assert redact(text) == "login failed for <address> at 3pm"


def test_app_password_hint():
    exc = Exception("b'[ALERT] Application-specific password required: https://x (Failure)'")
    assert APP_PASSWORD_HINT in describe_error(exc)


def test_bad_login_hint_and_no_address():
    exc = Exception("[AUTHENTICATIONFAILED] Invalid credentials for me@example.com")
    out = describe_error(exc)
    assert BAD_LOGIN_HINT in out
    assert "@" not in out


def test_long_messages_truncated():
    out = describe_error(Exception("x" * 1000))
    assert len(out) <= 200
