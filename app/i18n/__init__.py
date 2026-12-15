"""User-facing strings. The text lives in en.json; t() looks a key up and fills {placeholders}."""

import json
from pathlib import Path

STRINGS = json.loads((Path(__file__).parent / "en.json").read_text(encoding="utf-8"))


def t(key, **values):
    text = STRINGS.get(key, key)
    return text.format(**values) if values else text
