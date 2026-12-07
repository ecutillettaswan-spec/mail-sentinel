"""Header pre-filter tests. All headers here are made up (this repo is public)."""

import pytest

from sentinel.config import Org, Personal, Vip
from sentinel.prefilter import (
    canonical_address,
    domain_matches,
    extract_facts,
    org_domain,
    parse_authentication_results,
)

ME = "student@gmail.com"
PERSONAL = Personal(
    applied_colleges=[
        Org(name="University of Michigan", domains=["umich.edu"], aliases=["UMich"]),
        Org(name="Example State University", domains=["example.edu"]),
    ],
    application_platforms=[Org(name="Common App", domains=["commonapp.org"])],
    vips=[Vip(name="Pat Boss", emails=["pat@work.example"])],
)

GMAIL_PASS = (
    "mx.google.com; dkim=pass header.i=@umich.edu header.s=s1 header.b=abc; "
    "spf=pass (google.com: domain of bounce@admissions.umich.edu designates 192.0.2.1 "
    "as permitted sender) smtp.mailfrom=bounce@admissions.umich.edu; "
    "dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=umich.edu"
)


def raw(*headers: tuple[str, str]) -> bytes:
    return ("\r\n".join(f"{k}: {v}" for k, v in headers) + "\r\n\r\n").encode()


def facts(*headers, provider="gmail", my=(ME,)):
    return extract_facts(
        raw(*headers), account_id="t", provider=provider, personal=PERSONAL, my_addresses=my
    )


# ------------------------------------------------------------ authentication


def test_genuine_college_portal_update():
    f = facts(
        ("Received", "by 2002:a05:6000::1 with SMTP id x; Sat, 5 Dec 2026 10:00:00 -0800"),
        ("ARC-Authentication-Results", "i=1; mx.google.com; dkim=pass header.i=@umich.edu"),
        ("Received", "from mail.umich.edu (mail.umich.edu [192.0.2.1]) by mx.google.com"),
        ("Authentication-Results", GMAIL_PASS),
        ("From", "University of Michigan Admissions <admissions@umich.edu>"),
        ("To", ME),
        ("Subject", "An update is available in your applicant portal"),
        ("Message-ID", "<abc@umich.edu>"),
    )
    assert f.auth.verdict == "pass"
    assert f.auth.dmarc == "pass" and f.auth.dmarc_policy == "reject"
    assert f.auth.spf == "pass"
    assert f.auth.dkim == ["pass:umich.edu"]
    assert f.sender_match.kind == "applied_college"
    assert f.sender_match.name == "University of Michigan"
    assert f.warnings == []
    assert f.to_me_directly is True
    assert f.bulk_signals == []


def test_subdomain_sender_matches_college():
    f = facts(("From", "Admissions <noreply@admissions.umich.edu>"))
    assert f.sender_match.name == "University of Michigan"


def test_forged_pass_below_real_fail_is_ignored():
    """A sender can add their own Authentication-Results; the provider's sits on top."""
    f = facts(
        ("Authentication-Results", "mx.google.com; spf=fail smtp.mailfrom=x@umich.edu; "
                                   "dmarc=fail (p=REJECT) header.from=umich.edu"),
        ("From", "University of Michigan <decisions@umich.edu>"),
        ("Authentication-Results", "mx.google.com; dmarc=pass header.from=umich.edu"),
    )
    assert f.auth.verdict == "fail"
    assert f.auth.conflicting_results is True
    assert "FAILED authentication" in f.warnings[0]


def test_untrusted_authserv_is_ignored():
    f = facts(
        ("Authentication-Results", "mx.microsoft.com; dkim=pass header.d=umich.edu; dmarc=pass"),
        ("From", "admissions@umich.edu"),
    )
    assert f.auth.verdict == "unknown"
    assert f.auth.trusted_headers_found is False


def test_lookalike_domain_fake_decision():
    """The step 5 test case: a 'decision' from a non-college address."""
    f = facts(
        ("Authentication-Results", "mx.google.com; dkim=pass header.d=umich-admissions.net; "
                                   "dmarc=pass header.from=umich-admissions.net"),
        ("From", "University of Michigan Admissions <decision@umich-admissions.net>"),
        ("Subject", "Your admission decision is ready"),
    )
    assert f.auth.verdict == "pass"  # the lookalike domain authenticates fine...
    assert f.sender_match is None    # ...but it isn't on the applied list
    assert f.warnings == [
        "From name mentions University of Michigan, but the address isn't one of its domains"
    ]


def test_alias_and_domain_in_display_name_count_as_claims():
    assert facts(("From", "UMich Decisions <x@evil.example>")).warnings
    assert facts(("From", "\"admissions.umich.edu\" <x@evil.example>")).warnings
    assert not facts(("From", "Michigan State <x@msu.edu>")).warnings


ICLOUD_HEADERS = [
    ("Authentication-Results", 'bimi.icloud.com; bimi=skipped reason="insufficient dmarc"'),
    ("Authentication-Results", "arc.icloud.com; arc=none"),
    ("Authentication-Results", "dmarc.icloud.com; dmarc=pass header.from=example.edu"),
    ("Authentication-Results", "dkim-verifier.icloud.com; dkim=pass (2048-bit key) "
                               "header.d=example.edu header.i=@example.edu header.b=xyz"),
    ("Authentication-Results", "spf.icloud.com; spf=pass (spf.icloud.com: domain of "
                               "b@mail.example.edu designates 192.0.2.9 as permitted sender) "
                               "smtp.mailfrom=b@mail.example.edu"),
]


def test_icloud_split_headers():
    f = facts(*ICLOUD_HEADERS, ("From", "Example State <apply@example.edu>"), provider="icloud")
    assert f.auth.verdict == "pass"
    assert (f.auth.dmarc, f.auth.spf) == ("pass", "pass")
    assert f.auth.dkim == ["pass:example.edu"]


def test_internal_delivery_has_no_stamp():
    """Gmail-to-Gmail and same-school mail never get a provider stamp."""
    assert facts(("From", "friend@gmail.com")).auth.internal_delivery is True
    school = facts(("From", "teacher@school.example"), my=("me@student.school.example",))
    assert school.auth.internal_delivery is True
    assert school.auth.verdict == "unknown"
    assert facts(("From", "x@other.example")).auth.internal_delivery is False
    stamped = facts(("Authentication-Results", "mx.google.com; dmarc=pass"),
                    ("From", "friend@gmail.com"))
    assert stamped.auth.internal_delivery is False


def test_gmail_headers_not_trusted_for_icloud_account():
    f = facts(("Authentication-Results", GMAIL_PASS), ("From", "a@umich.edu"), provider="icloud")
    assert f.auth.trusted_headers_found is False


def test_no_dmarc_record_falls_back_to_aligned_dkim():
    f = facts(
        ("Authentication-Results", "dmarc.icloud.com; dmarc=none header.from=example.edu"),
        ("Authentication-Results", "dkim-verifier.icloud.com; dkim=pass header.d=mail.example.edu"),
        ("From", "apply@example.edu"),
        provider="icloud",
    )
    assert f.auth.verdict == "pass"


def test_unaligned_dkim_only_is_unknown():
    f = facts(
        ("Authentication-Results", "dkim-verifier.icloud.com; dkim=pass header.d=sendgrid.net"),
        ("From", "apply@example.edu"),
        provider="icloud",
    )
    assert f.auth.verdict == "unknown"


def test_spf_hard_fail_without_dkim_is_fail():
    f = facts(
        ("Authentication-Results", "mx.google.com; spf=fail (google.com: domain of "
                                   "x@example.edu does not designate 203.0.113.5 as permitted "
                                   "sender) smtp.mailfrom=x@example.edu"),
        ("From", "apply@example.edu"),
    )
    assert f.auth.verdict == "fail"
    assert "FAILED authentication" in f.warnings[0]


def test_bestguesspass_counts_as_pass():
    f = facts(("Authentication-Results", "mx.google.com; dmarc=bestguesspass header.from=a.example"),
              ("From", "x@a.example"))
    assert f.auth.verdict == "pass"


def test_semicolons_inside_comments():
    authserv, results = parse_authentication_results(
        "mx.google.com; spf=pass (odd; comment; here) smtp.mailfrom=a@umich.edu; "
        "dmarc=pass header.from=umich.edu"
    )
    assert authserv == "mx.google.com"
    assert [(r.method, r.result) for r in results] == [("spf", "pass"), ("dmarc", "pass")]
    assert results[0].props["smtp.mailfrom"] == "a@umich.edu"


def test_authserv_with_version_number():
    authserv, results = parse_authentication_results("mx.google.com 1; dmarc=pass")
    assert authserv == "mx.google.com"
    assert results[0].result == "pass"


# ------------------------------------------------------------ bulk + person signals


def test_bulk_signals():
    f = facts(
        ("From", "Campus News <no-reply@news.example.edu>"),
        ("List-Unsubscribe", "<mailto:unsub@example.edu>"),
        ("List-Id", "news.example.edu"),
        ("Precedence", "bulk"),
        ("Auto-Submitted", "auto-generated"),
        ("Feedback-ID", "123:campaign:esp"),
    )
    assert f.bulk_signals == [
        "has List-Unsubscribe header",
        "has List-Id header (mailing list)",
        "Precedence: bulk",
        "Auto-Submitted: auto-generated",
        "no-reply sender address",
        "sent through a bulk mailer (Feedback-ID header)",
    ]


@pytest.mark.parametrize("local", ["noreply", "no_reply", "do-not-reply", "notifications",
                                   "noreply+abc", "bounces-123"])
def test_noreply_variants(local):
    assert "no-reply sender address" in facts(("From", f"{local}@x.example")).bulk_signals


@pytest.mark.parametrize("local", ["admissions", "pat", "info", "noreplyguy"])
def test_not_noreply(local):
    assert "no-reply sender address" not in facts(("From", f"{local}@x.example")).bulk_signals


def test_personal_reply_from_vip():
    f = facts(
        ("From", "Pat Boss <Pat@work.example>"),
        ("To", "S. Tudent <s.t.u.d.e.n.t+jobs@gmail.com>"),
        ("Cc", "coworker@work.example"),
        ("Subject", "Re: can you cover Saturday?"),
        ("In-Reply-To", "<prev@work.example>"),
    )
    assert f.sender_match.kind == "vip"
    assert f.is_reply is True
    assert f.to_me_directly is True  # Gmail ignores dots and +tags
    assert f.recipient_count == 2
    assert f.warnings == []


def test_vip_name_from_other_address_warns():
    f = facts(("From", "Pat Boss <pat.boss.urgent@freemail.example>"))
    assert f.sender_match is None
    assert f.warnings == ["From name matches VIP Pat Boss, but the address isn't theirs"]


def test_vip_failing_auth_warns():
    f = facts(("Authentication-Results", "mx.google.com; dmarc=fail header.from=work.example"),
              ("From", "Pat Boss <pat@work.example>"))
    assert "FAILED authentication" in f.warnings[0]


def test_not_addressed_to_me():
    f = facts(("From", "a@x.example"), ("To", "undisclosed-recipients:;"))
    assert f.to_me_directly is False
    assert facts(("From", "a@x.example"), my=()).to_me_directly is None


def test_reply_to_domain():
    f = facts(("From", "a@umich.edu"), ("Reply-To", "help@other.example"))
    assert f.reply_to_domain == "other.example"


def test_encoded_subject_decoded():
    f = facts(("From", "a@x.example"), ("Subject", "=?UTF-8?B?8J+OiSBDb25ncmF0dWxhdGlvbnM=?="))
    assert f.subject == "\U0001F389 Congratulations"


@pytest.mark.parametrize("data", [
    b"",
    b"\xff\xfe\x00 not headers at all",
    b"From: <<<>>>\r\nSubject: =?utf-8?q?broken\r\nTo: ,,,@@\r\n\r\n",
    b"Authentication-Results: ;;;===\r\nFrom: x\r\n\r\n",
])
def test_garbage_never_raises(data):
    f = extract_facts(data, account_id="t", provider="gmail", personal=PERSONAL)
    assert f.auth.verdict in {"pass", "fail", "unknown"}


# ------------------------------------------------------------ helpers


@pytest.mark.parametrize("domain,expected", [
    ("admissions.umich.edu", "umich.edu"),
    ("umich.edu", "umich.edu"),
    ("mail.example.co.uk", "example.co.uk"),
    ("a.b.example.com.au", "example.com.au"),
])
def test_org_domain(domain, expected):
    assert org_domain(domain) == expected


def test_domain_matches_subdomains_only():
    assert domain_matches("admissions.umich.edu", ["umich.edu"])
    assert not domain_matches("fakeumich.edu", ["umich.edu"])
    assert not domain_matches("umich.edu.evil.example", ["umich.edu"])
    assert not domain_matches("", ["umich.edu"])


def test_canonical_address():
    assert canonical_address("Name@me.com") == canonical_address("name@icloud.com")
    assert canonical_address("j.doe+x@gmail.com") == "jdoe@gmail.com"
    assert canonical_address("a.b@school.example") == "a.b@school.example"
