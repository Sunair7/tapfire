import pytest

from app.services.moderation import is_blocked, normalize_nickname


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ana", "Ana"),
        ("  Ana   Maria  ", "Ana Maria"),
        ("Ana\t\nMaria", "Ana Maria"),
        ("Ana Maria", "Ana Maria"),  # no-break space
        ("Ana　Maria", "Ana Maria"),  # ideographic space
        ("Ａｎａ", "Ana"),  # fullwidth letters -> NFKC
        ("José", "José"),  # combining accent composes
        ("Zoë_9-x", "Zoë_9-x"),
        ("Ли", "Ли"),
        ("ab", "ab"),
        ("x" * 16, "x" * 16),
        ("  " + "x" * 16 + "  ", "x" * 16),
    ],
)
def test_normalize_accepts(raw, expected):
    assert normalize_nickname(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "a",
        "  a  ",
        "x" * 17,
        "\U0001f600\U0001f600",
        "ab!",
        "S.am",
        "a​b",  # zero-width space
        "ab\x00",
        "<b>hi</b>",
        "ﬃ" * 6,  # NFKC expands each ligature to "ffi": 18 chars
        None,
        12,
        ["ab"],
        b"ab",
    ],
)
def test_normalize_rejects(raw):
    assert normalize_nickname(raw) is None


@pytest.mark.parametrize(
    "name", ["fuck", "Fuck", "f_u_c_k", "fu-ck", "F U C K", "fuck99", "9shit9"]
)
def test_blocks_profanity_and_separator_variants(name):
    assert is_blocked(name)


@pytest.mark.parametrize(
    "name",
    [
        "Scunthorpe",
        "Sam",
        "Ana",
        "Class",
        "Assassin",
        "Cocktail",
        "Essex",
        "Sussex",
        "Hancock",
        "Grape",
        "Matt",
        "Glasses",
    ],
)
def test_no_false_positives(name):
    assert not is_blocked(name)
