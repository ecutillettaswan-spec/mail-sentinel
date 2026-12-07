"""Header pre-filter: turn an email's raw headers into plain facts for Claude.

Code here never decides urgency. It reports facts (who sent it, did it pass sender
authentication, does it look bulk-sent, does the sender match a list in personal.yaml)
and warnings (e.g. "From name says University of Michigan but the address isn't
theirs"). Claude weighs them.

Authentication: only Authentication-Results headers stamped by the receiving provider
are trusted (mx.google.com for Gmail, *.icloud.com for iCloud). Anyone can put an
Authentication-Results header in a message they send, and real mail often carries
results from servers it passed through, so all others are ignored. The provider adds
its headers on top, so for each method the topmost trusted result wins.
"""

from __future__ import annotations

import re
from email import policy
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.utils import getaddresses, parseaddr
from typing import Iterable, Literal, NamedTuple

from pydantic import BaseModel

from .config import Org, Personal

TRUSTED_AUTHSERV = {
    "gmail": ("mx.google.com",),
    "icloud": ("icloud.com",),  # spf., dkim-verifier., dmarc.icloud.com, ...
}
PASS_RESULTS = {"pass", "bestguesspass"}  # bestguesspass: Gmail, aligned but no DMARC record

# Second-level labels of two-part public suffixes like co.uk, com.au, ac.jp.
_TWO_PART_SLDS = {"co", "com", "ac", "edu", "org", "net", "gov"}
_GMAIL_DOMAINS = {"gmail.com", "googlemail.com"}
_ICLOUD_DOMAINS = {"icloud.com", "me.com", "mac.com"}

_NOREPLY_RE = re.compile(
    r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer[-_.]?daemon|notifications?|bounces?)"
    r"([-_.+]|$)",
    re.IGNORECASE,
)
_BULK_MAILER_HEADERS = {
    "feedback-id": "sent through a bulk mailer (Feedback-ID header)",
    "x-ses-outgoing": "sent through a bulk mailer (Amazon SES)",
    "x-mailgun-sid": "sent through a bulk mailer (Mailgun)",
    "x-sg-eid": "sent through a bulk mailer (SendGrid)",
    "x-mc-user": "sent through a bulk mailer (Mailchimp)",
}

_RESULT_RE = re.compile(r"^\s*([a-z0-9_-]+)\s*=\s*([a-z0-9_-]+)(.*)$", re.IGNORECASE | re.DOTALL)
_PROP_RE = re.compile(r'([a-z0-9_-]+\.[a-z0-9_-]+)\s*=\s*("[^"]*"|[^\s;]+)', re.IGNORECASE)
_COMMENT_RE = re.compile(r"\(([^()]*)\)")
_POLICY_RE = re.compile(r"\bp=([a-z]+)", re.IGNORECASE)

MAX_SUBJECT = 300


# ---------------------------------------------------------------- models


class SenderMatch(BaseModel):
    kind: Literal["applied_college", "application_platform", "vip"]
    name: str


class AuthSummary(BaseModel):
    verdict: Literal["pass", "fail", "unknown"]
    dmarc: str | None = None
    dmarc_policy: str | None = None  # the sender domain's policy: none/quarantine/reject
    spf: str | None = None
    dkim: list[str] = []  # "result:domain" per signature
    trusted_headers_found: bool = False
    conflicting_results: bool = False  # trusted headers disagree (often forwarding)
    # No provider stamp because it never left the provider: Gmail-to-Gmail, or within
    # the same school/work domain. Mail spoofed from outside would carry a stamp.
    internal_delivery: bool = False


class EmailFacts(BaseModel):
    account: str
    message_id: str | None = None
    date: str | None = None
    from_name: str = ""
    from_address: str = ""
    from_domain: str = ""
    reply_to_domain: str | None = None
    subject: str = ""
    to_me_directly: bool | None = None  # my address in To/Cc (None: unknown)
    recipient_count: int = 0
    is_reply: bool = False
    bulk_signals: list[str] = []
    auth: AuthSummary
    sender_match: SenderMatch | None = None
    warnings: list[str] = []


class AuthResult(NamedTuple):
    method: str
    result: str
    props: dict[str, str]
    policy: str | None


# ---------------------------------------------------------------- helpers


def org_domain(domain: str) -> str:
    """Approximate registrable domain: admissions.umich.edu -> umich.edu."""
    labels = [label for label in domain.lower().strip(".").split(".") if label]
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _TWO_PART_SLDS:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def domain_matches(domain: str, org_domains: Iterable[str]) -> bool:
    """True if domain is one of org_domains or a subdomain of one."""
    d = domain.lower().strip(".")
    if not d:
        return False
    return any(d == o.lower() or d.endswith("." + o.lower()) for o in org_domains)


def canonical_address(address: str) -> str:
    """Normalize so aliases of one mailbox compare equal (plus tags, Gmail dots, me.com)."""
    local, _, domain = address.strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    if domain in _GMAIL_DOMAINS:
        local, domain = local.replace(".", ""), "gmail.com"
    elif domain in _ICLOUD_DOMAINS:
        domain = "icloud.com"
    return f"{local}@{domain}"


def _domain_of(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().strip("\"<>").lower()
    return value.rpartition("@")[2] or None


def _get(msg: EmailMessage, name: str) -> str:
    try:
        value = msg.get(name)
        return " ".join(str(value).split()) if value is not None else ""
    except Exception:  # malformed header: treat as missing
        return ""


def _get_all(msg: EmailMessage, name: str) -> list[str]:
    try:
        return [" ".join(str(v).split()) for v in msg.get_all(name) or []]
    except Exception:
        return []


def _split_top_level(text: str, sep: str = ";") -> list[str]:
    """Split on sep, ignoring separators inside (comments)."""
    parts, buf, depth = [], [], 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _strip_comments(text: str) -> str:
    previous = None
    while previous != text:
        previous, text = text, _COMMENT_RE.sub(" ", text)
    return text


# ---------------------------------------------------------------- authentication


def parse_authentication_results(value: str) -> tuple[str, list[AuthResult]]:
    """Parse one Authentication-Results header into (authserv-id, results)."""
    segments = _split_top_level(" ".join(value.split()))
    head = _strip_comments(segments[0]).split()
    authserv = head[0].lower() if head else ""
    results = []
    for segment in segments[1:]:
        match = _RESULT_RE.match(_strip_comments(segment))
        if not match:
            continue
        method, result, rest = match[1].lower(), match[2].lower(), match[3]
        props = {k.lower(): v.strip('"') for k, v in _PROP_RE.findall(rest)}
        policy_ = None
        if method == "dmarc":
            for comment in _COMMENT_RE.findall(segment):
                if found := _POLICY_RE.search(comment):
                    policy_ = found[1].lower()
        results.append(AuthResult(method, result, props, policy_))
    return authserv, results


def _is_trusted(authserv: str, trusted: tuple[str, ...]) -> bool:
    return any(authserv == t or authserv.endswith("." + t) for t in trusted)


def summarize_auth(header_values: list[str], provider: str, from_domain: str) -> AuthSummary:
    trusted = TRUSTED_AUTHSERV.get(provider, ())
    by_method: dict[str, list[AuthResult]] = {}
    found = False
    for value in header_values:  # top of the message first
        authserv, results = parse_authentication_results(value)
        if not _is_trusted(authserv, trusted):
            continue
        found = True
        for r in results:
            by_method.setdefault(r.method, []).append(r)

    spf_list = by_method.get("spf", [])
    dmarc_list = by_method.get("dmarc", [])
    dkim_list = by_method.get("dkim", [])
    spf = spf_list[0] if spf_list else None
    dmarc = dmarc_list[0] if dmarc_list else None
    dkim = [
        (r.result, _domain_of(r.props.get("header.d") or r.props.get("header.i")) or "?")
        for r in dkim_list
    ]
    conflicting = len({r.result for r in spf_list}) > 1 or len({r.result for r in dmarc_list}) > 1

    return AuthSummary(
        verdict=_verdict(dmarc, spf, dkim, from_domain),
        dmarc=dmarc.result if dmarc else None,
        dmarc_policy=dmarc.policy if dmarc else None,
        spf=spf.result if spf else None,
        dkim=[f"{result}:{domain}" for result, domain in dkim],
        trusted_headers_found=found,
        conflicting_results=conflicting,
    )


def _verdict(
    dmarc: AuthResult | None,
    spf: AuthResult | None,
    dkim: list[tuple[str, str]],
    from_domain: str,
) -> Literal["pass", "fail", "unknown"]:
    # DMARC is the real answer to "is the From domain genuine?"
    if dmarc and dmarc.result in PASS_RESULTS:
        return "pass"
    if dmarc and dmarc.result == "fail":
        return "fail"
    # No DMARC verdict: fall back to a DKIM or SPF pass aligned with the From domain.
    dkim_pass = [d for result, d in dkim if result == "pass"]
    if from_domain:
        org = org_domain(from_domain)
        if any(org_domain(d) == org for d in dkim_pass):
            return "pass"
        spf_domain = _domain_of(spf.props.get("smtp.mailfrom")) if spf else None
        if spf and spf.result == "pass" and spf_domain and org_domain(spf_domain) == org:
            return "pass"
    if spf and spf.result == "fail" and not dkim_pass:
        return "fail"
    return "unknown"


# ---------------------------------------------------------------- sender + bulk


def bulk_signals(msg: EmailMessage, from_address: str) -> list[str]:
    keys = {k.lower() for k in msg.keys()}
    signals = []
    if "list-unsubscribe" in keys:
        signals.append("has List-Unsubscribe header")
    if "list-id" in keys:
        signals.append("has List-Id header (mailing list)")
    precedence = _get(msg, "Precedence").lower()
    if precedence in {"bulk", "list", "junk"}:
        signals.append(f"Precedence: {precedence}")
    auto = _get(msg, "Auto-Submitted").lower()
    if auto and auto != "no":
        signals.append(f"Auto-Submitted: {auto}")
    if _NOREPLY_RE.match(from_address.partition("@")[0]):
        signals.append("no-reply sender address")
    signals += [label for header, label in _BULK_MAILER_HEADERS.items() if header in keys]
    return signals


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9.@-]+", " ", text.lower()).strip()


def _mentions(haystack: str, needle: str) -> bool:
    needle = _norm(needle)
    if not needle:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


def match_sender(from_address: str, from_domain: str, personal: Personal) -> SenderMatch | None:
    me = canonical_address(from_address) if from_address else ""
    for vip in personal.vips:
        if me and me in {canonical_address(e) for e in vip.emails if e}:
            return SenderMatch(kind="vip", name=vip.name)
    for org in personal.applied_colleges:
        if domain_matches(from_domain, org.domains):
            return SenderMatch(kind="applied_college", name=org.name)
    for org in personal.application_platforms:
        if domain_matches(from_domain, org.domains):
            return SenderMatch(kind="application_platform", name=org.name)
    return None


def claim_warnings(from_name: str, from_address: str, from_domain: str, personal: Personal) -> list[str]:
    """From-name claims that the address doesn't back up (a common phishing trick)."""
    haystack = _norm(from_name)
    if not haystack:
        return []
    warnings = []
    orgs: list[Org] = [*personal.applied_colleges, *personal.application_platforms]
    for org in orgs:
        names = [org.name, *org.aliases, *org.domains]
        if any(_mentions(haystack, n) for n in names) and not domain_matches(from_domain, org.domains):
            warnings.append(f"From name mentions {org.name}, but the address isn't one of its domains")
    me = canonical_address(from_address) if from_address else ""
    for vip in personal.vips:
        if vip.name and _mentions(haystack, vip.name):
            if me not in {canonical_address(e) for e in vip.emails if e}:
                warnings.append(f"From name matches VIP {vip.name}, but the address isn't theirs")
    return warnings


# ---------------------------------------------------------------- main entry


def extract_facts(
    raw_headers: bytes,
    *,
    account_id: str,
    provider: str,
    personal: Personal,
    my_addresses: Iterable[str] = (),
) -> EmailFacts:
    """Facts about one message from its raw header bytes. Never raises on bad input."""
    try:
        msg = BytesHeaderParser(policy=policy.default).parsebytes(raw_headers)
    except Exception:
        msg = EmailMessage()

    from_name, from_address = parseaddr(_get(msg, "From"))
    from_address = from_address.lower() if "@" in from_address else ""
    from_domain = from_address.rpartition("@")[2]
    reply_to = parseaddr(_get(msg, "Reply-To"))[1]

    recipients = [
        addr.lower()
        for _, addr in getaddresses(_get_all(msg, "To") + _get_all(msg, "Cc"))
        if "@" in addr
    ]
    mine = {canonical_address(a) for a in my_addresses if a}
    to_me = any(canonical_address(r) in mine for r in recipients) if mine else None

    subject = _get(msg, "Subject")
    is_reply = bool(_get(msg, "In-Reply-To") or _get(msg, "References")) or bool(
        re.match(r"^\s*(re|aw|sv)\s*:", subject, re.IGNORECASE)
    )

    auth = summarize_auth(_get_all(msg, "Authentication-Results"), provider, from_domain)
    my_orgs = {org_domain(a.rpartition("@")[2]) for a in my_addresses if a and "@" in a}
    if not auth.trusted_headers_found and from_domain and org_domain(from_domain) in my_orgs:
        auth.internal_delivery = True
    match = match_sender(from_address, from_domain, personal)

    warnings = claim_warnings(from_name, from_address, from_domain, personal)
    if match and auth.verdict == "fail":
        warnings.insert(
            0,
            f"Sender looks like {match.name} ({match.kind.replace('_', ' ')}) "
            "but FAILED authentication: possibly forged",
        )

    return EmailFacts(
        account=account_id,
        message_id=_get(msg, "Message-ID") or None,
        date=_get(msg, "Date") or None,
        from_name=from_name,
        from_address=from_address,
        from_domain=from_domain,
        reply_to_domain=_domain_of(reply_to) if "@" in reply_to else None,
        subject=subject[:MAX_SUBJECT],
        to_me_directly=to_me,
        recipient_count=len(recipients),
        is_reply=is_reply,
        bulk_signals=bulk_signals(msg, from_address),
        auth=auth,
        sender_match=match,
        warnings=warnings,
    )
