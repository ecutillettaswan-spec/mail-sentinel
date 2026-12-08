"""Turn a raw email into header bytes and readable body text."""

from __future__ import annotations

import re
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser

_SKIP_TAGS = {"script", "style", "head", "title", "noscript"}
_BLOCK_TAGS = {
    "p", "div", "br", "tr", "li", "ul", "ol", "table", "section", "article",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "hr",
}
# Invisible characters marketing mail pads its preview text with.
_INVISIBLE_RE = re.compile(r"[­͏​-‏⁠﻿]")
# Signs that a sender's "plain text" version is really HTML run through a bad converter:
# stylesheet rules and undecoded entities like &nbsp;&zwnj;.
_CSS_RULE_RE = re.compile(r"[\w\-.#:,* ]+\{[^{}]*:[^{}]*\}")
_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z]+);", re.IGNORECASE)
# A real tag (<p>, </td>, <v:background ...>) or comment, not a <https://...> link.
_TAG_RE = re.compile(r"<(?:/?[a-z][a-z0-9]*(?::[a-z0-9]+)?(?:\s[^<>]*)?/?>|!--)", re.IGNORECASE)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self.skipping += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self.skipping = max(0, self.skipping - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:
        pass
    return "".join(parser.parts)


def tidy(text: str) -> str:
    text = _INVISIBLE_RE.sub("", text.replace("\r", ""))
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def header_bytes(raw: bytes) -> bytes:
    """Everything up to the first blank line."""
    for sep in (b"\r\n\r\n", b"\n\n"):
        end = raw.find(sep)
        if end != -1:
            return raw[: end + len(sep)]
    return raw


def _decode(payload: bytes, charset: str | None) -> str:
    try:
        return payload.decode(charset or "utf-8", "replace")
    except LookupError:  # unknown charset name
        return payload.decode("utf-8", "replace")


def _content(part) -> str:
    try:
        return part.get_content()
    except Exception:
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            return ""
        return _decode(payload, part.get_content_charset()) if isinstance(payload, bytes) else str(payload)


def looks_broken(plain: str) -> bool:
    """A plain-text part full of stylesheet rules, HTML entities or HTML tags."""
    sample = plain[:5000]
    return (len(_CSS_RULE_RE.findall(sample)) >= 3 or len(_ENTITY_RE.findall(sample)) >= 10
            or len(_TAG_RE.findall(sample)) >= 5)


def body_text(raw: bytes, limit: int = 8000) -> str:
    """Readable body: the text/plain part, else the HTML part as text. Never raises.

    A plain part that is really mangled HTML loses to the HTML part when there is one.
    """
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        plain_part = msg.get_body(preferencelist=("plain",))
        html_part = msg.get_body(preferencelist=("html",))
    except Exception:
        return ""
    plain = _content(plain_part) if plain_part is not None else ""
    if html_part is not None and (not plain or looks_broken(plain)):
        return tidy(html_to_text(_content(html_part)))[:limit]
    if len(_TAG_RE.findall(plain[:5000])) >= 5:  # HTML sent as "plain text", no HTML part
        plain = html_to_text(plain)
    return tidy(plain)[:limit]
