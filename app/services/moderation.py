"""Nickname cleanup and profanity check."""

import re
import unicodedata

from better_profanity import profanity

profanity.load_censor_words()

# Letters and digits in any script, underscore, hyphen, space.
NICKNAME_RE = re.compile(r"[\w\- ]{2,16}")
# Hangul fillers count as letters but render blank: they allow empty or look-alike names.
INVISIBLE_RE = re.compile("[\u115f\u1160\u3164\uffa0]")
# Spaces are not stripped: "Ana L" must not become "anal".
SEPARATORS_RE = re.compile(r"[\d_\-]")


def normalize_nickname(raw):
    """Return the cleaned nickname, or None if it breaks the rules."""
    # Checked before normalizing, which is very slow on long text built to be slow.
    if not isinstance(raw, str) or len(raw) > 64:
        return None
    name = " ".join(unicodedata.normalize("NFKC", raw).split())
    if INVISIBLE_RE.search(name) or not NICKNAME_RE.fullmatch(name):
        return None
    return name


def is_blocked(name):
    # Also check with digits and separators removed ("bad_word99"), and letters spaced out
    # one by one ("b a d") joined up. Spaces between real words stay.
    variants = {name, SEPARATORS_RE.sub("", name)}
    parts = name.split()
    if len(parts) > 1 and all(len(p) == 1 for p in parts):
        variants.add("".join(parts))
    return any(profanity.contains_profanity(v) for v in variants)
