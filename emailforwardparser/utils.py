import email.errors
import email.header
import re
import unicodedata
from re import Match

# A run of RFC 2047 encoded words ("=?utf-8?q?caf=C3=A9?="), where adjacent words
# may be separated by spaces or tabs that are not part of the decoded text. The
# encoded text cannot contain "?" and a word never spans lines.
_ENCODED_WORD = r"=\?[^?\s]+\?[bBqQ]\?[^?\n]*\?="
ENCODED_WORDS = re.compile(rf"{_ENCODED_WORD}(?:[ \t]*{_ENCODED_WORD})*")


def is_graphic(char: str) -> bool:
    """Check if a character is a graphic character."""
    if char in {"\n", "\r", "\t"}:
        return True
    return unicodedata.category(char)[0] in {"L", "M", "N", "P", "S", "Z"}


def decode_encoded_words(match: Match[str]) -> str:
    """Decode one run of encoded words, or keep it verbatim when it cannot be decoded."""
    words = match.group(0)
    try:
        return "".join(
            part.decode(charset or "ascii", errors="replace") if isinstance(part, bytes) else part
            for part, charset in email.header.decode_header(words)
        )
    except LookupError, UnicodeError, email.errors.HeaderParseError:
        return words


def remove_non_graphic(s: str) -> str:
    """Drop every character is_graphic() rejects.

    Each distinct character is judged once: a body has thousands of characters but
    rarely more than a few hundred distinct ones, and str.translate() does the rest.
    """
    rejected = {ord(char): None for char in set(s) if not is_graphic(char)}
    return s.translate(rejected) if rejected else s


def preprocess_string(s: str) -> str:
    s = remove_non_graphic(s)
    # Decode encoded words in place. email.header.decode_header() on the whole
    # text would join every line into one (so no line-anchored pattern could
    # match) and raises on an unknown charset or invalid bytes.
    return ENCODED_WORDS.sub(decode_encoded_words, s)
