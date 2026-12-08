from urllib.parse import parse_qs

import httpx
import pytest

from sentinel.alerts import PUSHOVER_URL, AlertError, Pushover, build_alert, pushover_from_env


def test_urgent_is_a_normal_push_not_an_emergency():
    alert = build_alert("urgent", "iCloud", "Example State: decision ready in portal")
    assert alert.title == "URGENT · iCloud"
    form = alert.form()
    assert form["priority"] == "0" and "retry" not in form and "expire" not in form


def test_suspicious_is_normal_priority_warning():
    alert = build_alert("suspicious", "Gmail", "Claims to be Example State, sent from elsewhere")
    assert alert.title == "Possible fake · Gmail"
    assert alert.message.startswith("Possible fake: Claims")
    assert alert.form()["priority"] == "0" and "retry" not in alert.form()


@pytest.mark.parametrize("category", ["important", "promo", "junk", "receipts", "personal"])
def test_other_categories_do_not_push(category):
    assert build_alert(category, "iCloud", "x") is None


def test_addresses_stripped_and_length_capped():
    alert = build_alert("urgent", "iCloud", "Reply to admissions@example.edu " + "x" * 2000)
    assert "@" not in alert.message
    assert len(alert.form()["message"]) == 1024


def fake_pushover(status: int, body: dict):
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
        assert str(request.url) == PUSHOVER_URL
        return httpx.Response(status, json=body)

    return Pushover("app-token", "user-key", client=httpx.Client(transport=httpx.MockTransport(handler))), sent


def test_send_posts_form():
    pushover, sent = fake_pushover(200, {"status": 1, "request": "abc"})
    pushover.send(build_alert("urgent", "iCloud", "Portal update"))
    assert sent[0]["token"] == "app-token" and sent[0]["user"] == "user-key"
    assert sent[0]["priority"] == "0" and sent[0]["message"] == "Portal update"


def test_send_raises_on_refusal():
    pushover, _ = fake_pushover(400, {"status": 0, "errors": ["user identifier is invalid"]})
    with pytest.raises(AlertError, match="user identifier is invalid"):
        pushover.send(build_alert("suspicious", "iCloud", "x"))


def test_send_raises_on_network_error():
    def boom(request):
        raise httpx.ConnectError("down")

    pushover = Pushover("t", "u", client=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(AlertError, match="couldn't reach Pushover"):
        pushover.send(build_alert("urgent", "iCloud", "x"))


def test_from_env_needs_both():
    assert pushover_from_env({"PUSHOVER_APP_TOKEN": "t"}) is None
    assert isinstance(pushover_from_env({"PUSHOVER_APP_TOKEN": "t", "PUSHOVER_USER_KEY": "u"}), Pushover)
