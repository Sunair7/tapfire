"""Nickname cleanup and profanity check."""

import re
import unicodedata

from better_profanity import profanity

profanity.load_censor_words()

# Letters and digits in any script, underscore, hyphen, space.
NICKNAME_RE = re.compile(r"[\w\- ]{2,16}")
SEPARATORS_RE = re.compile(r"[\d_\- ]")


def normalize_nickname(raw):
    """Return the cleaned nickname, or None if it breaks the rules."""
    if not isinstance(raw, str):
        return None
    name = " ".join(unicodedata.normalize("NFKC", raw).split())
    return name if NICKNAME_RE.fullmatch(name) else None


def is_blocked(name):
    # Also check with digits and separators removed, so "bad_word99" is caught.
    squashed = SEPARATORS_RE.sub("", name)
    return profanity.contains_profanity(name) or profanity.contains_profanity(squashed)
