"""HTTP pages, plus i18n completeness against docs/CONTRACT.md."""

import json
import re
from pathlib import Path

import pytest
from flask import template_rendered

from app.data.demo_quiz import DEMO_QUIZ
from app.services import game_state as gs

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def rendered(flask_app):
    """(template name, context) of every template rendered during the test."""
    seen = []

    def record(_sender, template, context, **_extra):
        seen.append((template.name, context))

    template_rendered.connect(record, flask_app)
    yield seen
    template_rendered.disconnect(record, flask_app)


def create(http):
    resp = http.post("/host")
    assert resp.status_code == 302
    match = re.search(r"/host/(\d{6})$", resp.headers["Location"])
    assert match, resp.headers["Location"]
    return match.group(1)


def test_home(http, rendered):
    assert http.get("/").status_code == 200
    assert rendered[-1][0] == "home.html"


def test_post_host_creates_game_and_remembers_host(http):
    code = create(http)
    game = gs.get_game(code)
    assert game is not None
    with http.session_transaction() as session:
        assert session["host_tokens"] == [[code, game.host_token]]


def test_get_host_is_not_allowed(http):
    assert http.get("/host").status_code == 405


def test_host_screen_for_creator(flask_app, http, rendered, monkeypatch):
    monkeypatch.setitem(flask_app.config, "PUBLIC_URL", "https://quiz.example")
    code = create(http)
    resp = http.get(f"/host/{code}")
    assert resp.status_code == 200
    name, ctx = rendered[-1]
    assert name == "host/game.html"
    assert ctx["code"] == code
    assert ctx["join_url"] == f"https://quiz.example/play?code={code}"
    assert ctx["join_url_display"] == "quiz.example/play"
    svg_tag = str(ctx["qr_svg"]).split(">", 1)[0]
    assert svg_tag.startswith("<svg") and "viewBox=" in svg_tag and "width=" not in svg_tag
    assert (ctx["quiz_title"], ctx["total_questions"], ctx["max_players"]) == (
        DEMO_QUIZ["title"],
        5,
        60,
    )
    assert code.encode() in resp.data


def test_host_screen_forbidden_for_another_browser(flask_app, http, rendered):
    code = create(http)
    resp = flask_app.test_client().get(f"/host/{code}")
    assert resp.status_code == 403
    name, ctx = rendered[-1]
    assert (name, ctx["status"], ctx["message_key"]) == ("error.html", 403, "error.forbidden_page")


@pytest.mark.parametrize("code", ["999999", "abc", "1234567"])
def test_host_screen_unknown_code(http, rendered, code):
    create(http)
    if gs.get_game(code):
        pytest.skip("random code collision")
    assert http.get(f"/host/{code}").status_code == 404
    name, ctx = rendered[-1]
    assert (name, ctx["status"], ctx["message_key"]) == ("error.html", 404, "error.not_found_page")


def test_session_keeps_the_last_five_games(http, monkeypatch):
    # Codes in descending order: the session cookie is JSON with sorted keys, so a cap that
    # relies on dict insertion order would drop the newest-but-one game instead of the oldest.
    draws = iter([900000, 800000, 700000, 600000, 500000, 400000])
    monkeypatch.setattr(gs.secrets, "randbelow", lambda _n: next(draws))
    codes = [create(http) for _ in range(6)]
    assert http.get(f"/host/{codes[0]}").status_code == 403
    for code in codes[1:]:
        assert http.get(f"/host/{code}").status_code == 200


@pytest.mark.parametrize(
    ("query", "prefill"),
    [
        ("?code=123456", "123456"),
        ("?code=12ab", ""),
        ("?code=12345", ""),
        ("?code=1234567", ""),
        ("?code=123456%0A", ""),
        ("?code=%3Cscript%3E", ""),
        ("", ""),
    ],
)
def test_play_prefill_is_sanitized(http, rendered, query, prefill):
    resp = http.get(f"/play{query}")
    assert resp.status_code == 200
    name, ctx = rendered[-1]
    assert (name, ctx["prefill_code"]) == ("player/play.html", prefill)


# ---- i18n ----


def contract_error_codes():
    text = (ROOT / "docs" / "CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("### Error codes", 1)[1].split("###", 1)[0]
    return re.findall(r"^\| `([a-z_]+)` \|", section, re.M)


def test_contract_error_table_parses():
    codes = contract_error_codes()
    assert len(codes) == 19 and {"invalid", "not_host", "already_joined"} <= set(codes)


def test_backend_only_uses_contract_error_codes():
    used = set()
    for path in ("app/services/game_state.py", "app/sockets.py"):
        source = (ROOT / path).read_text(encoding="utf-8")
        used |= set(re.findall(r'GameError\("([a-z_]+)"\)', source))
        used |= set(re.findall(r'"error": "([a-z_]+)"', source))
    assert used and used <= set(contract_error_codes())


def test_en_json_has_every_error_key():
    strings = json.loads((ROOT / "app" / "i18n" / "en.json").read_text(encoding="utf-8"))
    needed = [f"error.{code}" for code in contract_error_codes()] + [
        "error.not_found_page",
        "error.forbidden_page",
        "error.rate_limited_page",
        "error.server_page",
    ]
    missing = [k for k in needed if not isinstance(strings.get(k), str) or not strings[k].strip()]
    assert missing == []


def test_every_literal_t_key_exists():
    strings = json.loads((ROOT / "app" / "i18n" / "en.json").read_text(encoding="utf-8"))
    paths = [*(ROOT / "app" / "templates").rglob("*.html"), *(ROOT / "app").rglob("*.py")]
    paths += (ROOT / "app" / "static" / "js").glob("*.js")
    missing = set()
    for path in paths:
        source = path.read_text(encoding="utf-8")
        # t('key') and t("key"); a key ending in "." is a prefix joined with ~ in Jinja.
        for key in re.findall(r"""\bt\(\s*['"]([a-z0-9_.]+)['"]""", source):
            if not key.endswith(".") and key not in strings:
                missing.add(f"{path.name}: {key}")
    assert missing == set()


def test_phase_4_strings_match_the_contract():
    from app.services.progression import BADGES, TITLES

    strings = json.loads((ROOT / "app" / "i18n" / "en.json").read_text(encoding="utf-8"))
    text = (ROOT / "docs" / "CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("## 10.", 1)[1].split("### Strings the backend uses", 1)[1]
    rows = dict(re.findall(r"^\| `([a-z_.]+)` \| (.+?) \|$", section, re.M))
    assert {"flash.claimed", "flash.claim_failed", "auth.claim_pending"} <= set(rows)
    assert {k: strings.get(k) for k in rows} == rows
    # Keys built at runtime: titles and badges (pages, player.js) and progress reasons.
    built = [f"level.title.{title}" for _, title in TITLES]
    built += [f"badge.{code}.{part}" for code in BADGES for part in ("name", "desc")]
    built += [f"progress.{reason}" for reason in ("anonymous", "own_game", "not_saved")]
    assert [k for k in built if not strings.get(k)] == []
