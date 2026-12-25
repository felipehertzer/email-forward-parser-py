from __future__ import annotations

from dataclasses import dataclass, field
from itertools import islice
from re import Match, Pattern

from emailforwardparser import loop, regexs, utils


@dataclass(slots=True)
class MailboxResult:
    """Class storing the name and address of a mailbox."""

    name: str = ""
    address: str = ""


@dataclass(slots=True)
class ParseBodyResult:
    """A body split around the forwarded message."""

    # What the forwarder wrote before the forwarded message.
    message: str = ""
    # The line that starts the forwarded message, or "" when its headers do.
    separator: str = ""
    # The forwarded message: its headers and body, with the messages it quotes.
    email: str = ""


@dataclass(slots=True)
class OriginalMetadata:
    """Class storing metadata of original content in forwarded message."""

    date: str = ""
    subject: str = ""
    body: str = ""
    from_: MailboxResult = field(default_factory=MailboxResult)
    to: list[MailboxResult] = field(default_factory=list)
    cc: list[MailboxResult] = field(default_factory=list)


@dataclass(slots=True)
class ForwardMetadata:
    """Result object storing forwarded email metadata."""

    forwarded: bool = False
    message: str = ""
    email: OriginalMetadata = field(default_factory=OriginalMetadata)


def parse_subject(subject: str) -> str | None:
    """What follows a forwarding prefix ("Fwd:", "TR:", ...) in a subject. None without a prefix."""
    match = loop.loop_regexes_match(regexs.SUBJECT, subject)
    return match[1].strip() if match else None


def parse_body(body: str, forwarded: bool) -> ParseBodyResult:
    """Split a body around the forwarded message it holds.

    A separator line ("Begin forwarded message:", "---------- Forwarded message ---------", ...)
    marks the forwarded message. When the subject said the email is forwarded, a "From:" line
    can mark it too. Without either, the result is empty. Of a forwarded thread, the message is
    the one the forwarder forwarded: the first one, which quotes the others.
    """
    body = regexs.CARRIAGE_RETURN.sub("\n", body)
    body = regexs.BYTE_ORDER_MARK.sub("", body)
    body = regexs.TRAILING_NON_BREAKING_SPACE.sub("", body)
    body = regexs.NON_BREAKING_SPACE.sub(" ", body)
    separator = message_separator(body)
    if separator and separator.end() < len(body):
        return ParseBodyResult(
            message=body[: separator.start()].strip(),
            separator=separator.group().strip(),
            email=body[separator.end() :].strip(),
        )

    if forwarded and (from_ := loop.first_match(regexs.ORIGINAL_FROM, body)):
        return ParseBodyResult(
            message=body[: from_.start()].strip(), email=body[from_.start() :].strip()
        )
    return ParseBodyResult()


def message_separator(text: str) -> Match[str] | None:
    """The first separator line that starts a message."""
    separators = (
        next(filter(starts_message, regex.finditer(text)), None)
        for regex in regexs.SEPARATOR
        if loop.may_match(regex, text)
    )
    # The first listed on a tie.
    return min(filter(None, separators), key=lambda separator: separator.start(), default=None)


def starts_message(separator: Match[str]) -> bool:
    """Whether a separator starts a message.

    Every one does but Outlook's, a bare line of underscores: signatures and legal notices use
    that line too, so it only counts above a message's "From:" line.
    """
    if separator.group().strip().strip("_"):
        return True
    next_line = regexs.NEXT_LINE.match(separator.string, separator.end())
    return next_line is not None and bool(loop.first_match(regexs.ORIGINAL_FROM, next_line[1]))


def message_end(text: str, separator: str) -> int:
    """Where the forwarded message ends in `text`, which starts with it.

    The first message it quotes starts there, with a separator line or a "From:" line of its own.
    """
    # A separator that names the sender stands for the message's own "From:" line.
    own = 0 if sender_and_date(separator) else 1
    from_lines = sorted(
        match.start()
        for regex in regexs.ORIGINAL_FROM
        if loop.may_match(regex, text)
        for match in islice(regex.finditer(text), own + 1)
    )
    ends = from_lines[own : own + 1]
    if quoted := message_separator(text):
        ends.append(quoted.start())
    return min(ends, default=len(text))


def parse_original_body(text: str) -> str:
    """The body of a message: what follows its headers."""
    for regexes in [
        regexs.ORIGINAL_SUBJECT,
        regexs.ORIGINAL_CC,
        regexs.ORIGINAL_TO,
        regexs.ORIGINAL_REPLY_TO,
    ]:
        header = loop.first_match(regexes, text)
        if header is None:
            continue
        after = text[header.end() :]
        # Blank lines alone between two of these headers are not a body.
        following = loop.first_match(regexes, after)
        repeated = following is not None and not after[: following.start()].strip()
        if after.startswith("\n\n") and not repeated:
            return after.strip()
    subject = loop.first_match(regexs.ORIGINAL_SUBJECT + regexs.ORIGINAL_SUBJECT_LAX, text)
    return text[subject.end() if subject else 0 :].strip()


def parse_original_email(text: str, separator: str) -> OriginalMetadata:
    """Read the forwarded message of a ParseBodyResult: its email, and the separator starting it.

    The headers are the message's own. Its body goes on with the messages it quotes.
    """
    text = regexs.BYTE_ORDER_MARK.sub("", text)
    text = regexs.QUOTE_LINE_BREAK_OPTIONAL.sub("", text)
    text = regexs.QUOTE_LINE_BREAK.sub("", text)
    text = regexs.QUOTE.sub("", text)
    text = regexs.FOUR_SPACES.sub("", text)
    end = message_end(text, separator)
    message, quoted = text[:end], text[end:]
    return OriginalMetadata(
        body=f"{parse_original_body(message)}\n\n{quoted.strip()}".strip(),
        from_=parse_original_from(message, separator),
        to=parse_original_to(message),
        cc=parse_original_cc(message),
        subject=parse_original_subject(message),
        date=parse_original_date(message, separator),
    )


def parse_original_from(text: str, separator: str) -> MailboxResult:
    """The sender of the forwarded message, whom an Outlook 2019 separator can name."""
    if named := sender_and_date(separator):
        return named[0]

    authors = parse_mailbox(regexs.ORIGINAL_FROM, text)
    if authors and authors[0].address:
        return authors[0]
    if authors and authors[0].name:
        # Some clients (e.g. Gmail) wrap a long "From:" line right after the "<",
        # leaving the address on the next line. Rejoin such lines and retry before
        # settling for a name without an address.
        joined = regexs.WRAPPED_ADDRESS_BRACKET.sub(r"\1", text)
        author = parse_mailbox(regexs.ORIGINAL_FROM, joined)[0]
        if author.address:
            return author
        return MailboxResult(authors[0].name.rstrip("<[ ").strip(), "")

    match = loop.loop_regexes_match(regexs.ORIGINAL_FROM_LAX, text)
    return prepare_mailbox(match[2], match[3]) if match else MailboxResult()


def sender_and_date(separator: str) -> tuple[MailboxResult, str] | None:
    """The sender and date an Outlook 2019 separator gives ('On …, "Name" <address> wrote:')."""
    match = loop.first_match(regexs.SEPARATOR_WITH_INFORMATION, separator)
    if match is None:
        return None
    return prepare_mailbox(match["from_name"], match["from_address"]), match["date"].strip()


def parse_original_to(text: str) -> list[MailboxResult]:
    recipients = parse_mailbox(regexs.ORIGINAL_TO, text)
    if recipients:
        return recipients

    text = loop.loop_regexes_replace(regexs.ORIGINAL_SUBJECT_LAX, text)
    text = loop.loop_regexes_replace(regexs.ORIGINAL_DATE_LAX, text)
    text = loop.loop_regexes_replace(regexs.ORIGINAL_CC_LAX, text)
    return parse_mailbox(regexs.ORIGINAL_TO_LAX, text)


def parse_original_cc(text: str) -> list[MailboxResult]:
    recipients = parse_mailbox(regexs.ORIGINAL_CC, text)
    if recipients:
        return recipients

    text = loop.loop_regexes_replace(regexs.ORIGINAL_SUBJECT_LAX, text)
    text = loop.loop_regexes_replace(regexs.ORIGINAL_DATE_LAX, text)
    return parse_mailbox(regexs.ORIGINAL_CC_LAX, text)


def parse_original_subject(text: str) -> str:
    match = loop.loop_regexes_match(regexs.ORIGINAL_SUBJECT, text) or loop.loop_regexes_match(
        regexs.ORIGINAL_SUBJECT_LAX, text
    )
    return match[1].strip() if match else ""


def parse_original_date(text: str, separator: str) -> str:
    """The date of the forwarded message, as an Outlook 2019 separator or a header writes it."""
    if named := sender_and_date(separator):
        return named[1]

    match = loop.loop_regexes_match(regexs.ORIGINAL_DATE, text)
    if not match:
        text = loop.loop_regexes_replace(regexs.ORIGINAL_SUBJECT_LAX, text)
        match = loop.loop_regexes_match(regexs.ORIGINAL_DATE_LAX, text)
    return match[1].strip() if match else ""


def parse_mailbox(regexes: list[Pattern[str]], text: str) -> list[MailboxResult]:
    match = loop.loop_regexes_match(regexes, text)
    if match:
        mailboxes_line = match[-1].strip()
        if mailboxes_line:
            mailboxes = []
            mailbox_regexes = (
                regexs.MAILBOX if "mailto:" in mailboxes_line else regexs.MAILBOX_WITHOUT_MAILTO
            )
            while mailboxes_line:
                mailbox_match = loop.loop_regexes_match(mailbox_regexes, mailboxes_line)
                if mailbox_match:
                    if len(mailbox_match) == 3:
                        name = mailbox_match[1]
                        address = mailbox_match[2]
                    else:
                        name = ""
                        address = mailbox_match[1]
                    mailboxes.append(prepare_mailbox(name, address))
                    mailboxes_line = mailboxes_line.replace(mailbox_match[0], "", 1).strip()
                    if mailboxes_line and mailboxes_line[0] in regexs.MAILBOX_SEPARATORS:
                        mailboxes_line = mailboxes_line[1:].strip()
                else:
                    mailboxes.append(prepare_mailbox("", mailboxes_line))
                    mailboxes_line = ""
            return mailboxes
    return []


def prepare_mailbox(name: str, address: str) -> MailboxResult:
    name = name.strip()
    address = address.strip()

    if not loop.first_match(regexs.MAILBOX_ADDRESS, address):
        name = address
        address = ""
    if address == name:
        name = ""
    return MailboxResult(name.strip(), address.strip())


def get_forwarded_metadata(body: str, subject: str | None = None) -> ForwardMetadata:
    # An empty subject counts as none, including one that preprocessing leaves empty.
    subject = utils.preprocess_string(subject) if subject else None
    forwarded_subject = parse_subject(subject) if subject else None
    result = ForwardMetadata(forwarded=forwarded_subject is not None)

    if not subject or result.forwarded:
        body_result = parse_body(utils.preprocess_string(body), result.forwarded)
        result.message = body_result.message
        if body_result.email:
            result.forwarded = True
            result.email = parse_original_email(body_result.email, body_result.separator)
    # The subject the message was forwarded with, unless it only holds the prefix.
    result.email.subject = forwarded_subject or result.email.subject
    return result
