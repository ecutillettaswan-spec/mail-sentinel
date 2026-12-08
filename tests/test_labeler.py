import http.client
import json
import threading

import pytest
from helpers import make_cfg

from sentinel.evalset import EvalMessage, load_labels, save_labels, save_messages
from sentinel.labeler import LabelServer


@pytest.fixture
def server(tmp_path):
    messages = {
        f"icloud/inbox/7/{n}": EvalMessage(
            key=f"icloud/inbox/7/{n}", account="icloud", provider="icloud", folder="inbox",
            sources=["recent"], received=f"2026-12-0{n}T09:00:00",
            headers=f"From: Sender {n} <s{n}@x.example>\r\nSubject: <b>Email {n}</b>\r\n\r\n",
            body="<script>alert(1)</script> plain body",
        )
        for n in (1, 2)
    }
    save_messages(messages, tmp_path)
    srv = LabelServer(("127.0.0.1", 0), make_cfg(), tmp_path)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def request(srv, method, path, body=None, host=None, token=True):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Host": host or f"127.0.0.1:{port}", "Content-Type": "application/json"}
    if token:
        headers["X-Token"] = srv.token
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, data


def test_page_has_token_and_strict_csp(server):
    status, data = request(server, "GET", "/", token=False)
    assert status == 200
    page = data.decode()
    assert server.token in page and "__TOKEN__" not in page
    assert f'nonce="{server.nonce}"' in page


def test_items_newest_first(server):
    status, data = request(server, "GET", "/api/items")
    assert status == 200
    items = json.loads(data)["items"]
    assert [it["subject"] for it in items] == ["<b>Email 2</b>", "<b>Email 1</b>"]
    assert items[0]["icloud"] is True


def test_rejects_wrong_host_and_missing_token(server):
    assert request(server, "GET", "/api/items", host="evil.example")[0] == 403
    assert request(server, "GET", "/", host="evil.example:80", token=False)[0] == 403
    assert request(server, "GET", "/api/items", token=False)[0] == 403
    assert request(server, "POST", "/api/label", {"key": "icloud/inbox/7/1"}, token=False)[0] == 403


def test_label_saves_to_csv(server, tmp_path):
    key = "icloud/inbox/7/1"
    status, data = request(server, "POST", "/api/label",
                           {"key": key, "category": "Promo", "apple_category": "promotions",
                            "notes": "college\nmarketing"})
    assert status == 200 and json.loads(data)["labeled"] == 1
    row = load_labels(tmp_path)[key]
    assert (row["category"], row["apple_category"], row["notes"]) == ("promo", "promotions", "college marketing")


def test_save_keeps_edits_made_outside_the_page(server, tmp_path):
    # Someone edits labels.csv directly (Excel, a script) while the page is open...
    rows = load_labels(tmp_path)
    rows["icloud/inbox/7/2"]["category"] = "receipts"
    save_labels(rows, tmp_path)
    # ...then labels a different email in the page. The outside edit must survive.
    assert request(server, "POST", "/api/label", {"key": "icloud/inbox/7/1", "category": "promo"})[0] == 200
    after = load_labels(tmp_path)
    assert after["icloud/inbox/7/2"]["category"] == "receipts"
    assert after["icloud/inbox/7/1"]["category"] == "promo"
    items = {it["key"]: it for it in json.loads(request(server, "GET", "/api/items")[1])["items"]}
    assert items["icloud/inbox/7/2"]["category"] == "receipts"


@pytest.fixture
def compare_server(tmp_path):
    messages = {
        f"icloud/inbox/7/{n}": EvalMessage(
            key=f"icloud/inbox/7/{n}", account="icloud", provider="icloud", folder="inbox",
            sources=["recent"], received=f"2026-12-0{n}T09:00:00",
            headers=f"From: Sender {n} <s{n}@x.example>\r\nSubject: Email {n}\r\n\r\n", body="hi",
        )
        for n in (1, 2, 3)
    }
    save_messages(messages, tmp_path)
    rows = load_labels(tmp_path)
    for key, cat in [("icloud/inbox/7/1", "promo"), ("icloud/inbox/7/2", "junk"), ("icloud/inbox/7/3", "urgent")]:
        rows.setdefault(key, {"key": key})["category"] = cat
    save_labels(rows, tmp_path)
    guesses = [("icloud/inbox/7/1", "important"),   # file vs digest: different outcome
               ("icloud/inbox/7/2", "promo"),       # both filed: same outcome
               ("icloud/inbox/7/3", "suspicious")]  # both alerts, but a different alert
    (tmp_path / "predictions-v9.jsonl").write_text(
        "".join(json.dumps({"key": k, "category": c, "reason": f"because {c}"}) + "\n" for k, c in guesses),
        encoding="utf-8",
    )
    srv = LabelServer(("127.0.0.1", 0), make_cfg(), tmp_path, compare="v9")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_compare_flags_only_real_disagreements(compare_server):
    data = json.loads(request(compare_server, "GET", "/api/items")[1])
    assert data["compare"] == "v9"
    items = {it["key"]: it for it in data["items"]}
    assert items["icloud/inbox/7/1"]["claude"]["reason"] == "because important"
    assert {k for k, it in items.items() if it["disagrees"]} == {"icloud/inbox/7/1", "icloud/inbox/7/3"}


def test_compare_list_follows_new_labels(compare_server):
    # You decide Claude was right about email 1: it drops out of the review list.
    assert request(compare_server, "POST", "/api/label",
                   {"key": "icloud/inbox/7/1", "category": "important"})[0] == 200
    items = json.loads(request(compare_server, "GET", "/api/items")[1])["items"]
    assert {it["key"] for it in items if it["disagrees"]} == {"icloud/inbox/7/3"}


def test_without_compare_nothing_is_flagged(server):
    data = json.loads(request(server, "GET", "/api/items")[1])
    assert data["compare"] is None
    assert not any(it["disagrees"] for it in data["items"]) and all(it["claude"] is None for it in data["items"])


def test_second_copy_cannot_share_the_port(server, tmp_path):
    with pytest.raises(OSError):
        LabelServer(server.server_address, make_cfg(), tmp_path)


def test_label_validation(server):
    key = "icloud/inbox/7/1"
    assert request(server, "POST", "/api/label", {"key": key, "category": "nope"})[0] == 400
    assert request(server, "POST", "/api/label", {"key": key, "apple_category": "nope"})[0] == 400
    assert request(server, "POST", "/api/label", {"key": "missing", "category": "promo"})[0] == 404
    assert request(server, "POST", "/api/label", ["not", "a", "dict"])[0] == 400
