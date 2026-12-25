"""Forwards of a thread: the message forwarded, and those it quotes."""

from __future__ import annotations

import time

import pytest

from emailforwardparser.forward_parser import (
    MailboxResult,
    OriginalMetadata,
    get_forwarded_metadata,
)

JANE = MailboxResult("Jane Doe", "jane@example.com")
UNDERSCORES = "_" * 32
NOTICE = f"{UNDERSCORES}\nThis email is confidential."
OUTLOOK_THREAD = f"""Can you help?

{UNDERSCORES}
From: Jane Doe <jane@example.com>
Sent: Tuesday, 2 January 2024 10:00
To: Ed <ed@example.com>
Subject: RE: Budget

Two questions, please.

Jane

{UNDERSCORES}
From: Ed <ed@example.com>
Sent: Monday, 1 January 2024 09:00
To: Jane Doe <jane@example.com>
Cc: Ann <ann@example.com>
Subject: Budget

Our pitch.
"""
GMAIL_FORWARD = """---------- Forwarded message ---------
From: Jane Doe <jane@example.com>
Date: Mon, 1 Jan 2024 at 12:00 PM
Subject: Original subject
To: Ed <ed@example.com>

"""


def test_a_forwarded_thread_is_the_message_forwarded_with_those_it_quotes() -> None:
    result = get_forwarded_metadata(OUTLOOK_THREAD, "FW: Budget")

    assert result.message == "Can you help?"
    assert result.email.from_ == JANE
    assert result.email.date == "Tuesday, 2 January 2024 10:00"
    assert result.email.to == [MailboxResult("Ed", "ed@example.com")]
    # The copied person is the quoted message's.
    assert result.email.cc == []
    assert result.email.body == OUTLOOK_THREAD.partition("RE: Budget")[2].strip()


def test_a_thread_of_from_lines_is_its_first_message() -> None:
    # Outlook on a computer starts each message with its headers alone.
    result = get_forwarded_metadata(OUTLOOK_THREAD.replace(UNDERSCORES, ""), "FW: Budget")

    assert result.message == "Can you help?"
    assert result.email.from_ == JANE
    assert result.email.cc == []
    assert result.email.body.startswith("Two questions, please.")
    assert result.email.body.endswith("Our pitch.")


def test_a_line_of_underscores_above_no_message_is_text() -> None:
    forward = (
        f"FYI\n\n{NOTICE}\n\n{UNDERSCORES}\nFrom: Jane Doe <jane@example.com>\n"
        f"To: ed@example.com\nSubject: Hello\n\nHi Ed,\n\n{NOTICE}"
    )
    result = get_forwarded_metadata(forward, "FW: Hello")

    assert result.message == f"FYI\n\n{NOTICE}"
    assert result.email.from_ == JANE
    assert result.email.body == f"Hi Ed,\n\n{NOTICE}"
    assert get_forwarded_metadata(f"Hi,\n\n{NOTICE}").forwarded is False


def test_a_separator_below_a_note_names_the_sender() -> None:
    body = """FYI

On Mon, 1 Jan 2024, "Jane Doe" <jane@example.com> wrote:

    Hi Ed,

    From: Bob <bob@example.com>
    Sent: Sunday
    To: Jane Doe <jane@example.com>
    Subject: Budget

    Figures.
"""
    result = get_forwarded_metadata(body, "Fwd: Budget")

    assert result.message == "FYI"
    assert result.email.from_ == JANE
    assert result.email.date == "Mon, 1 Jan 2024"
    assert result.email.to == []
    assert result.email.body.startswith("Hi Ed,\n\nFrom: Bob")
    assert result.email.body.endswith("Figures.")


def test_a_body_goes_on_past_a_line_that_reads_as_a_header() -> None:
    body = "Hi,\nTo: the editor\n\nSubject: budget\nMore."

    assert get_forwarded_metadata(GMAIL_FORWARD + body).email.body == body


@pytest.mark.parametrize("subject", ["Fwd:", "FW: "])
def test_a_subject_of_the_prefix_alone_is_a_forward(subject: str) -> None:
    result = get_forwarded_metadata(f"{GMAIL_FORWARD}Hi", subject)

    assert result.forwarded is True
    assert result.email.subject == "Original subject"
    assert result.email.from_ == JANE

    result = get_forwarded_metadata("See attached", subject)
    assert result.forwarded is True
    assert result.email == OriginalMetadata()


@pytest.mark.parametrize("line", ["notice", "From: a@example.com"])
def test_many_separator_lines_parse_quickly(line: str) -> None:
    start = time.perf_counter()
    get_forwarded_metadata(f"{UNDERSCORES}\n{line}\n" * 5_000, "Fwd: x")

    assert time.perf_counter() - start < 2
