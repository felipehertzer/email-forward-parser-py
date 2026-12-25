from collections.abc import Iterable
from re import Match, Pattern

from .literals import REQUIRED_LITERALS


def may_match(regex: Pattern[str], string: str) -> bool:
    """False when `string` lacks text that every match of `regex` contains.

    Most patterns cannot match a given string, and each would otherwise scan all of it.
    """
    literal = REQUIRED_LITERALS.get(regex.pattern)
    return literal is None or literal in string


def loop_regexes_replace(regexes: Iterable[Pattern[str]], string: str) -> str:
    match = string
    for regex in regexes:
        if not may_match(regex, string):
            continue
        current_match = regex.sub("", string)
        if len(current_match) < len(match):
            match = current_match
            break
    return match


def first_match(regexes: Iterable[Pattern[str]], string: str) -> Match[str] | None:
    """The match that starts earliest, the first listed on a tie."""
    best: Match[str] | None = None
    for regex in regexes:
        if not may_match(regex, string):
            continue
        match = regex.search(string)
        if match and (best is None or match.start() < best.start()):
            best = match
            if match.start() == 0:
                # No later regex can match earlier, and ties keep the first one.
                break
    return best


def loop_regexes_match(regexes: Iterable[Pattern[str]], string: str) -> list[str]:
    """The groups of the first match (group 0 first, "" for one that took no part), or []."""
    match = first_match(regexes, string)
    return [match.group(), *match.groups(default="")] if match else []
