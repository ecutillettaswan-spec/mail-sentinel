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


def test_label_validation(server):
    key = "icloud/inbox/7/1"
    assert request(server, "POST", "/api/label", {"key": key, "category": "nope"})[0] == 400
    assert request(server, "POST", "/api/label", {"key": key, "apple_category": "nope"})[0] == 400
    assert request(server, "POST", "/api/label", {"key": "missing", "category": "promo"})[0] == 404
    assert request(server, "POST", "/api/label", ["not", "a", "dict"])[0] == 400
