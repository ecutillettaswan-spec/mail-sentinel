from sentinel.messages import body_text, header_bytes, html_to_text, tidy


def test_html_to_text_drops_scripts_and_styles():
    html = (
        "<html><head><title>T</title><style>p{color:red}</style></head><body>"
        "<p>Your decision&nbsp;is ready.</p><script>alert(1)</script>"
        "<div>Log in to the <a href='x'>portal</a>.</div></body></html>"
    )
    text = tidy(html_to_text(html))
    assert text == "Your decision is ready.\n\nLog in to the portal."


def test_tidy_removes_preview_padding():
    assert tidy("Hi‌͏ ​ there\r\n\n\n\nBye") == "Hi there\n\nBye"


def test_body_prefers_plain_text():
    raw = (
        b"From: a@example.edu\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/alternative; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nPlain version\r\n"
        b"--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>HTML version</p>\r\n--b--\r\n"
    )
    assert body_text(raw) == "Plain version"


MANGLED_PLAIN = (
    "body { margin: 0 !important; } table, td { border: 0; } .bull-list { font-family: Arial; } "
    + "&nbsp;&zwnj;" * 20
    + " Password Reset Requested"
)


def alternative(plain: str, html: str) -> bytes:
    return (
        b"From: a@example.edu\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/alternative; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n" + plain.encode() + b"\r\n"
        b"--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n" + html.encode() + b"\r\n--b--\r\n"
    )


def test_mangled_plain_part_loses_to_html():
    raw = alternative(MANGLED_PLAIN, "<style>body{margin:0}</style><p>A password reset was requested.</p>")
    assert body_text(raw) == "A password reset was requested."


def test_mangled_plain_part_kept_when_there_is_no_html():
    raw = b"Content-Type: text/plain; charset=utf-8\r\n\r\n" + MANGLED_PLAIN.encode()
    assert "Password Reset Requested" in body_text(raw)


def test_html_sent_as_plain_text():
    bulletin = ('DAILY BULLETIN <!--[if gte mso 9]><v:background fill="t"></v:background><![endif]-->'
                '<table><tr><td><p>News you can use</p></td></tr></table>')
    with_html = alternative(bulletin, "<p>DAILY BULLETIN</p><p>News you can use</p>")
    assert body_text(with_html) == "DAILY BULLETIN\n\nNews you can use"
    plain_only = b"Content-Type: text/plain; charset=utf-8\r\n\r\n" + bulletin.encode()
    assert "<" not in body_text(plain_only) and "News you can use" in body_text(plain_only)


def test_plain_text_full_of_links_is_kept():
    plain = "Log in here <https://portal.example.edu/login?id=1>.\n" + "".join(
        f"Link {n}: <https://example.edu/{n}> or <mailto:help{n}@example.edu>\n" for n in range(8)
    )
    assert body_text(alternative(plain, "<p>HTML version</p>")) == plain.strip()


def test_ordinary_plain_with_a_brace_or_entity_is_kept():
    plain = "Meeting at 3 {room 204}. Tom & Jerry say hi &amp; bye."
    assert body_text(alternative(plain, "<p>HTML version</p>")) == plain


def test_body_falls_back_to_html():
    raw = b"From: a@x.example\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>Only <b>HTML</b></p>"
    assert body_text(raw) == "Only HTML"


def test_body_limit():
    raw = b"Content-Type: text/plain\r\n\r\n" + b"x" * 500
    assert len(body_text(raw, limit=100)) == 100


def test_unknown_charset_and_truncation_never_raise():
    assert body_text(b"Content-Type: text/plain; charset=klingon\r\n\r\nHello") == "Hello"
    truncated = (
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n--b\r\n'
        b"Content-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\nSGVsbG8gd29y"
    )
    assert isinstance(body_text(truncated), str)
    assert body_text(b"") == ""
    assert body_text(b"\xff\xfe garbage") == "" or isinstance(body_text(b"\xff\xfe garbage"), str)


def test_header_bytes():
    assert header_bytes(b"A: 1\r\nB: 2\r\n\r\nbody") == b"A: 1\r\nB: 2\r\n\r\n"
    assert header_bytes(b"A: 1\n\nbody") == b"A: 1\n\n"
    assert header_bytes(b"A: 1") == b"A: 1"
