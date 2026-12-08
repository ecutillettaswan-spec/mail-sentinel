"""Local labeling page: `python -m sentinel eval label`.

Serves on 127.0.0.1 only. Every request must carry this computer's Host header, which
blocks DNS-rebinding tricks that would let a website read your mail through the page.
API calls must also carry a token minted per run, so other websites can't change
labels. Email text is only ever inserted as plain text, never as HTML.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .categories import APPLE_CATEGORIES, CATEGORIES, CATEGORY_HELP
from .config import Config, credentials_for
from .scoring import disagrees
from .evalset import (
    EVAL_DIR,
    EvalMessage,
    labeled_category,
    load_labels,
    load_messages,
    merge_labels,
    save_labels,
)
from .prefilter import extract_facts

PAGE = Path(__file__).with_name("labeler.html")
BODY_PREVIEW = 4000
MAX_NOTE = 500
MAX_REQUEST = 10_000


def load_guesses(path: Path) -> dict[str, dict]:
    """Claude's answers from a predictions file: category plus its reasoning."""
    guesses = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                record = json.loads(line)
                guesses[record["key"]] = {
                    "category": str(record.get("category", "")).lower(),
                    "reason": str(record.get("reason", "")),
                    "summary": str(record.get("summary", "")),
                }
    return guesses


def build_items(
    messages: dict[str, EvalMessage], rows: dict[str, dict[str, str]], cfg: Config,
    guesses: dict[str, dict] | None = None,
) -> list[dict]:
    order = {a.id: n for n, a in enumerate(cfg.accounts)}
    my_addresses = {a.id: [c.user] if (c := credentials_for(a)) else [] for a in cfg.accounts}
    items = []
    for key, m in messages.items():
        f = extract_facts(
            m.header_bytes(), account_id=m.account, provider=m.provider,
            personal=cfg.personal, my_addresses=my_addresses.get(m.account, []),
        )
        row = rows.get(key, {})
        items.append({
            "key": key,
            "account": m.account,
            "folder": m.folder,
            "received": m.received,
            "sources": m.sources,
            "icloud": m.provider == "icloud",
            "from_name": f.from_name,
            "from_address": f.from_address,
            "subject": f.subject,
            "body": m.body[:BODY_PREVIEW],
            "facts": {
                "auth": f.auth.verdict,
                "internal": f.auth.internal_delivery,
                "bulk": f.bulk_signals,
                "match": f.sender_match.name if f.sender_match else None,
                "warnings": f.warnings,
                "to_me": f.to_me_directly,
            },
            "category": row.get("category", ""),
            "apple_category": row.get("apple_category", ""),
            "notes": row.get("notes", ""),
            "claude": (guesses or {}).get(key),
        })
    items.sort(key=lambda it: it["received"], reverse=True)          # newest first...
    items.sort(key=lambda it: order.get(it["account"], len(order)))  # ...within each account
    return items


class LabelServer(HTTPServer):
    # On Windows, address reuse lets a second copy listen on the same port, and the
    # browser then talks to whichever copy answers, with stale labels. Fail instead.
    allow_reuse_address = os.name != "nt"

    def __init__(
        self, address: tuple[str, int], cfg: Config, directory: Path = EVAL_DIR,
        compare: str | None = None,
    ):
        super().__init__(address, LabelHandler)
        self.directory = directory
        self.compare = compare
        self.token = secrets.token_urlsafe(24)
        self.nonce = secrets.token_urlsafe(16)
        self.lock = threading.Lock()
        messages = load_messages(directory)
        self.rows = merge_labels(messages, load_labels(directory))
        save_labels(self.rows, directory)
        guesses = load_guesses(directory / f"predictions-{compare}.jsonl") if compare else None
        self.items = build_items(messages, self.rows, cfg, guesses)
        self.by_key = {it["key"]: it for it in self.items}

    def mark_disagreements(self) -> int:
        """Flag emails whose label and Claude's guess would be handled differently."""
        for it in self.items:
            it["disagrees"] = disagrees(it["category"], (it["claude"] or {}).get("category"))
        return sum(it["disagrees"] for it in self.items)

    @property
    def allowed_hosts(self) -> set[str]:
        port = self.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def labeled_count(self) -> int:
        return sum(labeled_category(row) is not None for row in self.rows.values())

    def refresh_from_disk(self) -> None:
        """Pick up edits made outside this page (Excel, scripts) so a save can't undo them."""
        for key, on_disk in load_labels(self.directory).items():
            if key in self.rows and on_disk != self.rows[key]:
                self.rows[key].update(on_disk)
                self.by_key[key].update({f: on_disk[f] for f in ("category", "apple_category", "notes")})


class LabelHandler(BaseHTTPRequestHandler):
    server: LabelServer

    def log_message(self, format, *args):  # keep request lines out of the terminal
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        nonce = self.server.nonce
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; img-src 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def _allowed(self, need_token: bool) -> bool:
        if self.headers.get("Host") not in self.server.allowed_hosts:
            self._json(403, {"error": "wrong host"})
            return False
        if need_token and not secrets.compare_digest(
            self.headers.get("X-Token", ""), self.server.token
        ):
            self._json(403, {"error": "missing or wrong token"})
            return False
        return True

    def do_GET(self):
        if self.path == "/":
            if self._allowed(need_token=False):
                page = (
                    PAGE.read_text(encoding="utf-8")
                    .replace("__TOKEN__", self.server.token)
                    .replace("__NONCE__", self.server.nonce)
                )
                self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path == "/api/items":
            if self._allowed(need_token=True):
                with self.server.lock:
                    self.server.mark_disagreements()
                self._json(200, {
                    "compare": self.server.compare,
                    "items": self.server.items,
                    "categories": list(CATEGORIES),
                    "help": CATEGORY_HELP,
                    "apple": list(APPLE_CATEGORIES),
                })
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/label":
            return self._json(404, {"error": "not found"})
        if not self._allowed(need_token=True):
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_REQUEST:
            return self._json(413, {"error": "bad request size"})
        try:
            data = json.loads(self.rfile.read(length))
            assert isinstance(data, dict)
        except Exception:
            return self._json(400, {"error": "bad JSON"})

        row = self.server.rows.get(str(data.get("key", "")))
        if row is None:
            return self._json(404, {"error": "unknown email"})

        updates = {}
        if "category" in data:
            value = str(data["category"]).strip().lower()
            if value and value not in CATEGORIES:
                return self._json(400, {"error": f"unknown category {value!r}"})
            updates["category"] = value
        if "apple_category" in data:
            value = str(data["apple_category"]).strip().lower()
            if value and value not in APPLE_CATEGORIES:
                return self._json(400, {"error": f"unknown Apple category {value!r}"})
            updates["apple_category"] = value
        if "notes" in data:
            updates["notes"] = " ".join(str(data["notes"]).split())[:MAX_NOTE]

        with self.server.lock:
            try:
                self.server.refresh_from_disk()
            except PermissionError:
                pass  # file locked by Excel; the save below reports it
            before = dict(row)
            row.update(updates)
            try:
                save_labels(self.server.rows, self.server.directory)
            except PermissionError:
                row.clear()
                row.update(before)
                return self._json(409, {
                    "error": "labels.csv is open in another program (Excel?). Close it and retry."
                })
            self.server.by_key[row["key"]].update(updates)
            labeled = self.server.labeled_count()
        self._json(200, {"ok": True, "labeled": labeled})


def serve(
    cfg: Config, port: int = 8765, open_browser: bool = True, directory: Path = EVAL_DIR,
    compare: str | None = None,
) -> int:
    if not (directory / "messages.jsonl").exists():
        print("No test set yet. Run first:  python -m sentinel eval pull")
        return 1
    if compare and not (directory / f"predictions-{compare}.jsonl").exists():
        print(f"No predictions named {compare!r}. Run first:  python -m sentinel eval classify --name {compare}")
        return 1
    try:
        server = LabelServer(("127.0.0.1", port), cfg, directory, compare)
    except PermissionError:
        print("labels.csv is open in another program (Excel?). Close it and try again.")
        return 1
    except OSError:
        print(f"Port {port} is taken: the labeling page is probably already running in another "
              "window. Stop that one (Ctrl+C) first, or add --port 8766.")
        return 1
    url =f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Labeling page: {url}")
    print(f"{server.labeled_count()} of {len(server.items)} labeled. Labels save as you go; Ctrl+C stops.")
    if compare:
        print(f"Claude ({compare}) disagrees with {server.mark_disagreements()} of your labels: "
              "click 'Review' at the top of the page to see them.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
