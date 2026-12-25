"""Regression tests for parser crashes, mis-parses and super-linear regexes."""

import base64
import re
import time
from collections.abc import Callable
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from functools import partial

from emailforwardparser import forward_parser as fp, loop, regexs, utils
from emailforwardparser.client import EmailParserClient
from emailforwardparser.forward_parser import MailboxResult

GMAIL_SEPARATOR = "---------- Forwarded message ---------"


def elapsed(parse: Callable[[], object]) -> float:
    start = time.perf_counter()
    parse()
    return time.perf_counter() - start


def raw_email(
    subject: str | None, body: str, content_type: str = "text/plain; charset=utf-8"
) -> str:
    encoded = base64.b64encode(body.encode()).decode()
    return (
        "From: Forwarder <forwarder@example.com>\n"
        "To: parser@example.com\n"
        + (f"Subject: {subject}\n" if subject is not None else "")
        + "MIME-Version: 1.0\n"
        + f"Content-Type: {content_type}\n"
        + "Content-Transfer-Encoding: base64\n\n"
        + f"{encoded}\n"
    )


def raw_emails(body: str) -> tuple[str, str]:
    """A forward with this body as a single text part, and as a part of a multipart."""
    multipart = MIMEMultipart()
    multipart["From"] = "Forwarder <forwarder@example.com>"
    multipart["Subject"] = "Fwd: s"
    multipart.attach(MIMEText(body, "plain", "utf-8"))
    return raw_email("Fwd: s", body), multipart.as_string()


def test_forwarded_body_ending_on_from_line_does_not_crash() -> None:
    result = fp.get_forwarded_metadata("note\nFrom: Jane <jane@example.com>", "Fwd: x")

    assert result.forwarded is True
    assert result.message == "note"
    assert result.email.from_ == MailboxResult("Jane", "jane@example.com")


def test_encoded_words_in_body_keep_line_structure() -> None:
    body = (
        f"Hi\n\n{GMAIL_SEPARATOR}\n"
        "From: =?utf-8?q?J=C3=B6rg?= <jorg@example.com>\n"
        "Subject: Hello\n"
        "To: bob@example.com\n\n"
        "Line one.\nLine two."
    )

    result = fp.get_forwarded_metadata(body)

    assert result.forwarded is True
    assert result.message == "Hi"
    assert result.email.from_ == MailboxResult("Jörg", "jorg@example.com")
    assert result.email.body == "Line one.\nLine two."


def test_undecodable_encoded_words_are_kept_verbatim() -> None:
    assert utils.preprocess_string("a =?x-unknown?q?b?= c") == "a =?x-unknown?q?b?= c"
    assert utils.preprocess_string("=?utf-8?q?=FF?=") == "\N{REPLACEMENT CHARACTER}"
    assert utils.preprocess_string("=?utf-8?q?a?= \t=?utf-8?q?b?=") == "ab"

    raw = raw_email("Fwd: hi", "body =?x-unknown?q?a?= here")
    assert EmailParserClient().get_original_metadata(raw).forwarded is True


def test_unknown_part_charset_falls_back_to_utf8() -> None:
    raw = raw_email(
        "Fwd: hi",
        f"note\n\n{GMAIL_SEPARATOR}\nFrom: Jane <jane@example.com>\nSubject: s\n\ncafé",
        content_type='text/plain; charset="unknown-8bit"',
    )
    client = EmailParserClient()

    result = client.get_original_metadata(raw)

    assert result.forwarded is True
    assert result.email.body == "café"
    assert client.get_original_eml(raw)["forward"] is True
    assert client._decode_bytes(b"x", "idna") == "x"
    assert client.get_decoded_str("YQ==", "no-such-charset") == "a"


def test_line_breaks_inside_parsed_values_never_reach_rebuilt_headers() -> None:
    body = (
        f"hi\n\n{GMAIL_SEPARATOR}\nFrom: Jane <jane@example.com>\n"
        "Date: Mon\rBcc: evil@example.com\nSubject: s\u2028more\nTo: bob@example.com\n\nbody\n"
    )
    raw = raw_email(None, body)
    client = EmailParserClient()

    metadata = client.get_original_metadata(raw)
    assert metadata.email.date == "Mon"
    assert metadata.email.subject == "s\u2028more"
    eml = client.get_original_eml(raw)["eml"]
    assert "Bcc" not in eml
    assert "Subject: s more\n" in eml


def test_byte_order_mark_pattern_does_not_eat_thorn_ff() -> None:
    thorn_ff = "3\N{LATIN SMALL LETTER THORN}FF"
    body = f"{GMAIL_SEPARATOR}\nFrom: Jane <jane@example.com>\nSubject: s\n\nSize: {thorn_ff}."

    assert fp.get_forwarded_metadata(body).email.body == f"Size: {thorn_ff}."
    assert regexs.BYTE_ORDER_MARK.sub("", "a\N{ZERO WIDTH NO-BREAK SPACE}b") == "ab"


def test_romanian_and_ukrainian_from_labels_match_without_space() -> None:
    romanian = f"{GMAIL_SEPARATOR}\nDe la: jane@example.com\nSubiectul: s\n\nbody"
    # Apple Mail (uk) "Від кого:" and "Тема:", with the Cyrillic letters that look Latin
    # spelled by name.
    from_label = (
        "\N{CYRILLIC CAPITAL LETTER VE}\N{CYRILLIC SMALL LETTER BYELORUSSIAN-UKRAINIAN I}д кого"
    )
    subject_label = (
        "\N{CYRILLIC CAPITAL LETTER TE}\N{CYRILLIC SMALL LETTER IE}м\N{CYRILLIC SMALL LETTER A}"
    )
    ukrainian = (
        "Початок листа, що пересилається:\n\n"
        f"{from_label}: jane@example.com\n{subject_label}: s\n\nbody"
    )

    for body in (romanian, ukrainian):
        assert fp.get_forwarded_metadata(body).email.from_ == MailboxResult("", "jane@example.com")


def test_lax_polish_cc_label_requires_colon() -> None:
    body = (
        "----- Forwarded Message ----- From: Jane <jane@example.com> "
        "To: Bob <bob@example.com> Sent: Mon Subject: Hi\n\nDwight says hi"
    )

    assert fp.get_forwarded_metadata(body, "Fwd: Hi").email.cc == []


def test_quote_marker_and_blank_lines_before_separator_stay_out_of_message() -> None:
    body = (
        "note\n>\n\nBegin forwarded message:\n\n"
        "From: Jane <jane@example.com>\nSubject: s\nTo: bob@example.com\n\nbody"
    )

    assert fp.get_forwarded_metadata(body).message == "note"


def test_blank_lines_between_repeated_headers_are_not_the_body() -> None:
    text = (
        "From: a@example.com\nCc: a@example.com\n\n\nCc: b@example.com\nTo: c@example.com\n\nBody"
    )

    assert fp.parse_original_body(text) == "Body"


def test_mailbox_address_keeps_optional_dot_semantics() -> None:
    assert fp.prepare_mailbox("", "user@localhost") == MailboxResult("", "user@localhost")
    assert fp.prepare_mailbox("", "a@b") == MailboxResult("a@b", "")


def test_blank_line_runs_parse_in_linear_time() -> None:
    header = f"{GMAIL_SEPARATOR}\nFrom: Jane <jane@example.com>\nSubject: s\nTo: b@example.com\n\n"

    assert elapsed(lambda: fp.get_forwarded_metadata("Hi\n" + "\n" * 20_000 + "x")) < 1
    assert elapsed(lambda: fp.get_forwarded_metadata(header + "a\n" + "\n" * 20_000 + "x")) < 1


def test_long_recipient_lines_parse_quickly() -> None:
    named = "A <a@example.com>, " * 600
    mailto = "<mailto:" * 800
    spaces = "x" + " " * 20_000 + "y"

    for line in (named, mailto, spaces):
        body = f"{GMAIL_SEPARATOR}\nFrom: a@example.com\nTo: {line}\n\nbody"
        assert elapsed(partial(fp.get_forwarded_metadata, body)) < 1

    long_token = "a@" + "b" * 30_000 + " x"
    assert elapsed(lambda: fp.prepare_mailbox("", long_token)) < 1


def test_lax_patterns_scan_whitespace_runs_once() -> None:
    text = "From: a" + " " * 20_000 + "\nSent:" + " " * 20_000 + "x"

    assert elapsed(lambda: loop.loop_regexes_match(regexs.ORIGINAL_FROM_LAX, text)) < 1
    assert elapsed(lambda: loop.loop_regexes_replace(regexs.ORIGINAL_DATE_LAX, text)) < 1
    assert loop.loop_regexes_replace(regexs.ORIGINAL_DATE_LAX, "To: a Sent: b") == "To: a"


def test_first_match_keeps_earliest_then_first_listed() -> None:
    def pattern(regexes: list[re.Pattern[str]], text: str) -> re.Pattern[str]:
        match = loop.first_match(regexes, text)
        assert match is not None
        return match.re

    later, earlier, tie = re.compile("c"), re.compile("b"), re.compile("bc")

    assert pattern([earlier, later], "abc") is earlier
    assert pattern([later, earlier], "abc") is earlier
    assert pattern([earlier, tie], "bc") is earlier


def test_a_from_whose_encoded_name_decodes_to_a_line_break_is_read_without_raising() -> None:
    """The email package refuses to build an address with a line break in it (ValueError),
    and raised it out of get_original_metadata, failing whoever parsed the email."""
    raw = (
        "From: =?utf-8?q?Jane=0D=0ABcc=3A_evil=40example=2Ecom?= <jane@example.com>\n"
        "To: =?utf-8?q?Bob=0A?= <bob@example.com>, =?x-unknown?q?Ann?= <ann@example.com>\n"
        "Subject: Hello\n\nNo forward here.\n"
    )
    client = EmailParserClient()

    metadata = client.get_original_metadata(raw)
    assert metadata.forwarded is False
    assert metadata.email.from_ == MailboxResult("Jane Bcc: evil@example.com", "jane@example.com")
    # A name in a charset Python has no codec for stays as it was written.
    assert metadata.email.to == [
        MailboxResult("Bob", "bob@example.com"),
        MailboxResult("=?x-unknown?q?Ann?=", "ann@example.com"),
    ]
    original = client.get_original_eml(raw)
    assert original["Send-To"] == "jane@example.com"
    assert original["eml"].startswith(raw.splitlines()[0])


def test_eight_bit_text_in_a_str_is_read_as_written() -> None:
    """Given a `str`, the email package turned the non-ASCII text of a part into Latin-1 bytes
    and backslash-u escapes before decoding it: "café €" read as "caf", U+FFFD and "\\u20ac"."""
    body = f"note\n\n{GMAIL_SEPARATOR}\nFrom: Jörg <jorg@example.com>\nSubject: s\n\ncafé €\n"
    raw = (
        "From: Forwarder <forwarder@example.com>\nSubject: Fwd: s\nMIME-Version: 1.0\n"
        "Content-Type: text/plain; charset=utf-8\nContent-Transfer-Encoding: 8bit\n\n" + body
    )
    client = EmailParserClient()

    metadata = client.get_original_metadata(raw)
    assert metadata.email.body == "café €"
    assert metadata.email.from_ == MailboxResult("Jörg", "jorg@example.com")
    # Quoted-printable that leaves non-ASCII text in place: that text is read as UTF-8.
    quoted = raw.replace("8bit", "quoted-printable").replace("café €", "café =E2=82=AC")
    assert client.get_original_metadata(quoted).email.body == "café €"
    # A part that is not text decodes with its charset, else UTF-8.
    binary = quoted.replace("text/plain; charset=utf-8", "application/x-note")
    assert client._get_part_text(client._parse_message(binary)).endswith("café €\n")
    # A `str` made with surrogate escapes still reads as the bytes they stand for.
    for cte in ("8bit", "quoted-printable"):
        escaped = (
            "Subject: s\nContent-Type: text/plain; charset=latin-1\n"
            f"Content-Transfer-Encoding: {cte}\n\ncaf\udce9=20\n"
        )
        assert client._get_part_text(client._parse_message(escaped)).startswith("café")


def test_eight_bit_eml_attachment_in_a_str_is_read_as_written() -> None:
    raw = (
        'From: F <f@example.com>\nContent-Type: multipart/mixed; boundary="b"\n\n--b\n'
        "Content-Type: application/octet-stream\n"
        'Content-Disposition: attachment; filename="saved.eml"\n'
        "Content-Transfer-Encoding: 8bit\n\nSubject: Café\n\nBody é\n--b--\n"
    )

    assert EmailParserClient().get_original_eml(raw)["eml"] == "Subject: Café\n\nBody é"


def test_rebuilt_email_keeps_a_date_that_is_not_an_rfc_5322_date() -> None:
    """The Date header class wrote a date it cannot read, such as Gmail's, as an empty header.
    A date that is not ASCII takes a UTF-8 header: a Date header holds no encoded word."""
    client = EmailParserClient()
    for date, written in [
        ("Mon, 1 Jan 2024 at 12:00 PM", "Mon, 1 Jan 2024 at 12:00 PM"),
        ("26. října 2021 14:25:08 GMT+3", "26. října 2021 14:25:08 GMT+3"),
        ("Mon, 1 Jan 2024 12:00:00 +0000", "Mon, 01 Jan 2024 12:00:00 +0000"),
    ]:
        body = (
            f"hi\n\n{GMAIL_SEPARATOR}\nFrom: Jane <jane@example.com>\nDate: {date}\n"
            "Subject: s\n\nbody\n"
        )
        for raw in raw_emails(body):
            eml = client.get_original_eml(raw)["eml"]
            assert f"Date: {written}\n" in eml
            assert client.get_original_metadata(eml).email.date == written


def test_rebuilt_email_writes_headers_that_cannot_be_encoded_words() -> None:
    """formataddr() raised on an address that is not ASCII (RFC 6532), and the default policy
    refused to write one, or a name without an address that is not ASCII (HeaderWriteError).
    A name without an address with a comma in it read back as two mailboxes."""
    body = (
        f"hi\n\n{GMAIL_SEPARATOR}\nFrom: Jörg <jörg@exämple.com>\nSubject: s\n"
        "To: bob@exämple.com\nCc: Müller, Hans\n\nbody\n"
    )
    client = EmailParserClient()
    for raw in raw_emails(body):
        eml = client.get_original_eml(raw)["eml"]
        original = client.get_original_metadata(eml).email

        assert 'CC: "Müller, Hans"\n' in eml
        assert original.from_ == MailboxResult("Jörg", "jörg@exämple.com")
        assert original.to == [MailboxResult("", "bob@exämple.com")]
        assert original.cc == [MailboxResult("Müller, Hans", "")]
    assert client._format_addresses([MailboxResult('Say "hi" \\ (x)', "")]) == (
        '"Say \\"hi\\" \\\\ (x)"'
    )
