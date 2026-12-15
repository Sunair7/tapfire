"""Sign up, log in, log out, safe `next`, cookie and config rules (docs/CONTRACT.md section 8)."""

from datetime import timedelta
from urllib.parse import quote

import pytest
from conftest import flashes, log_in
from markupsafe import escape
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

import config
from app import db
from app.auth import safe_next
from app.i18n import t
from app.models import User

pytestmark = pytest.mark.usefixtures("clean_db")

SIGNUP = {"username": "Ana_1", "email": "Ana.Smith@Example.COM", "password": "correct horse"}


def signup(http, **over):
    return http.post("/signup", data={**SIGNUP, **over})


def users(flask_app):
    with flask_app.app_context():
        return [(u.username, u.email) for u in db.session.scalars(select(User))]


def is_logged_in(http):
    return http.get("/quizzes").status_code == 200


def field_errors(rendered):
    name, ctx = rendered[-1]
    assert name == "auth/signup.html"
    return {k: v for k, v in ctx["form"].errors.items() if v}


# ---- sign up -----------------------------------------------------------------


def test_signup_page(http, rendered):
    assert http.get("/signup").status_code == 200
    name, ctx = rendered[-1]
    assert name == "auth/signup.html"
    assert {"username", "email", "password"} <= set(ctx["form"]._fields)


def test_signup_success(flask_app, http):
    resp = signup(http)
    assert resp.status_code == 302 and resp.headers["Location"] == "/quizzes"
    assert flashes(http) == [("success", t("flash.signed_up", username="Ana_1"))]
    assert is_logged_in(http)
    with flask_app.app_context():
        user = db.session.scalar(select(User))
        assert user.username == "Ana_1"
        assert user.email == "ana.smith@example.com"
        assert "correct horse" not in user.password_hash
        assert user.password_hash.startswith("scrypt:")
        assert user.check_password("correct horse")
        assert not user.check_password("Correct horse")
        assert (user.xp, user.level, user.daily_streak, user.last_played_on) == (0, 1, 0, None)
        assert user.created_at.utcoffset() == timedelta(0)


def test_signup_trims_username_and_email(flask_app, http):
    assert signup(http, username="  bob  ", email="  bob@example.com ").status_code == 302
    assert users(flask_app) == [("bob", "bob@example.com")]


@pytest.mark.parametrize(
    "over, field, key",
    [
        ({"username": "ab"}, "username", "auth.error.username_format"),
        ({"username": "a" * 21}, "username", "auth.error.username_format"),
        ({"username": "ana smith"}, "username", "auth.error.username_format"),
        ({"username": "ana-smith"}, "username", "auth.error.username_format"),
        ({"username": "émile"}, "username", "auth.error.username_format"),
        ({"username": ""}, "username", "auth.error.username_format"),
        ({"username": "f_u_c_k"}, "username", "auth.error.username_blocked"),
        ({"username": "shit99"}, "username", "auth.error.username_blocked"),
        ({"email": "nope"}, "email", "auth.error.email_invalid"),
        ({"email": "ana@"}, "email", "auth.error.email_invalid"),
        ({"email": "ana@localhost"}, "email", "auth.error.email_invalid"),
        ({"email": ""}, "email", "auth.error.email_invalid"),
        ({"password": "1234567"}, "password", "auth.error.password_length"),
        ({"password": "x" * 129}, "password", "auth.error.password_length"),
        ({"password": ""}, "password", "auth.error.password_length"),
        ({"password": "ANA_1xyz", "username": "ana_1xyz"}, "password", "auth.error.password_same"),
        ({"password": "ANA.SMITH@example.com"}, "password", "auth.error.password_same"),
    ],
)
def test_signup_rule_errors(flask_app, http, rendered, over, field, key):
    resp = signup(http, **over)
    assert resp.status_code == 200
    assert field_errors(rendered) == {field: [t(key)]}
    assert str(escape(t(key))) in resp.get_data(as_text=True)
    assert users(flask_app) == []
    assert not is_logged_in(http)


@pytest.mark.parametrize("username", ["abc", "a" * 20, "A_b_9"])
def test_username_length_bounds_accepted(flask_app, http, username):
    assert signup(http, username=username).status_code == 302


@pytest.mark.parametrize("password", ["x" * 8, "x" * 128, " padded  "])
def test_password_length_bounds_accepted(flask_app, http, password):
    assert signup(http, password=password).status_code == 302
    with flask_app.app_context():
        assert db.session.scalar(select(User)).check_password(password)  # not trimmed


def test_username_taken_ignoring_case(flask_app, http, make_user, rendered):
    make_user("Ana_1", email="other@example.com")
    signup(http, username="aNA_1")
    assert field_errors(rendered) == {"username": [t("auth.error.username_taken")]}


def test_email_taken_ignoring_case(flask_app, http, make_user, rendered):
    make_user("someone", email="ana.smith@example.com")
    signup(http, email="ANA.SMITH@example.com")
    assert field_errors(rendered) == {"email": [t("auth.error.email_taken")]}


def test_database_enforces_username_unique_ignoring_case(flask_app, make_user):
    make_user("Bob")
    with pytest.raises(IntegrityError):
        make_user("bOB", email="bob2@example.com")


def test_database_enforces_unique_email(flask_app, make_user):
    make_user("bob")
    with pytest.raises(IntegrityError):
        make_user("bob2", email="bob@example.com")


# ---- log in --------------------------------------------------------------------


@pytest.fixture
def ana(make_user):
    return make_user("Ana_1", email="ana@example.com", password="correct horse")


def login(http, login="Ana_1", password="correct horse", url="/login", **extra):
    return http.post(url, data={"login": login, "password": password, **extra})


def test_login_page(http, rendered):
    assert http.get("/login").status_code == 200
    name, ctx = rendered[-1]
    assert name == "auth/login.html"
    assert {"login", "password", "remember"} <= set(ctx["form"]._fields)


@pytest.mark.parametrize(
    "name", ["Ana_1", "ana_1", "ANA_1", "ana@example.com", "ANA@Example.com", "  ana_1  "]
)
def test_login_by_username_or_email_any_case(http, ana, name):
    resp = login(http, login=name)
    assert resp.status_code == 302 and resp.headers["Location"] == "/quizzes"
    assert flashes(http) == [("success", t("flash.logged_in", username="Ana_1"))]
    assert is_logged_in(http)


@pytest.mark.parametrize(
    "name, password",
    [
        ("Ana_1", "wrong horse"),
        ("Ana_1", "CORRECT HORSE"),
        ("Ana_1", ""),
        ("nobody", "correct horse"),
        ("nobody@example.com", "correct horse"),
        ("", ""),
    ],
)
def test_login_failure_is_generic(http, ana, rendered, name, password):
    resp = login(http, login=name, password=password)
    assert resp.status_code == 200
    _name, ctx = rendered[-1]
    assert ctx["form"].form_errors == [t("auth.error.login_failed")]
    assert not any(ctx["form"].errors.get(f) for f in ("login", "password"))
    assert str(escape(t("auth.error.login_failed"))) in resp.get_data(as_text=True)
    assert not is_logged_in(http)


def remember_cookies(resp):
    return [c for c in resp.headers.getlist("Set-Cookie") if c.startswith("remember_token=")]


def test_remember_cookie_only_when_ticked(http, ana):
    assert remember_cookies(login(http)) == []
    http.post("/logout")
    (cookie,) = remember_cookies(login(http, remember="y"))
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Expires=" in cookie


def test_remember_cookie_logs_back_in(flask_app, ana):
    first = flask_app.test_client()
    login(first, remember="y")
    token = first.get_cookie("remember_token").value
    fresh = flask_app.test_client()  # new browser session, same remember cookie
    fresh.set_cookie("remember_token", token)
    assert is_logged_in(fresh)


def test_logout_requires_post(http, ana):
    login(http)
    assert http.get("/logout").status_code == 405
    assert is_logged_in(http)


def test_logout(http, ana):
    login(http, remember="y")
    with http.session_transaction() as session:  # drop the login flash
        session.pop("_flashes", None)
    resp = http.post("/logout")
    assert resp.status_code == 302 and resp.headers["Location"] == "/"
    assert flashes(http) == [("info", t("flash.logged_out"))]
    assert any(c.startswith("remember_token=;") for c in resp.headers.getlist("Set-Cookie"))
    assert not is_logged_in(http)


# ---- next ------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["/quizzes/new", "/quizzes?x=1", "/"])
def test_login_follows_relative_next(http, ana, target):
    resp = login(http, url=f"/login?next={quote(target)}")
    assert resp.headers["Location"] == target


def test_login_follows_next_from_form_field(http, ana):
    assert login(http, next="/quizzes/new").headers["Location"] == "/quizzes/new"


@pytest.mark.parametrize(
    "target",
    [
        "//evil.com",
        "///evil.com",
        "https://evil.com",
        "http:evil.com",
        "/\\evil.com",
        "\\\\evil.com",
        "/\t/evil.com",
        "/\n/evil.com",
        "javascript:alert(1)",
        "evil.com",
        "",
    ],
)
def test_login_ignores_unsafe_next(http, ana, target):
    resp = login(http, url=f"/login?next={quote(target)}")
    assert resp.headers["Location"] == "/quizzes"


@pytest.mark.parametrize(
    "target, expected",
    [
        ("/quizzes", "/quizzes"),
        ("/a/b?c=d#e", "/a/b?c=d#e"),
        ("//evil.com", None),
        ("/\\evil.com", None),
        ("https://evil.com/", None),
        ("/\x00", None),
        (None, None),
        (["/"], None),
    ],
)
def test_safe_next(target, expected):
    assert safe_next(target) == expected


def test_login_required_round_trip(http, ana):
    resp = http.get("/quizzes/new")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login?next=%2Fquizzes%2Fnew"
    assert flashes(http) == [("info", t("flash.login_required"))]
    assert login(http, url=resp.headers["Location"]).headers["Location"] == "/quizzes/new"


def test_header_shows_user_and_logout_form(http, ana):
    login(http)
    html = http.get("/quizzes").get_data(as_text=True)
    assert "Ana_1" in html and 'action="/logout" method="post"' in html


# ---- config ------------------------------------------------------------------------


def test_cookie_and_body_config():
    base = config.Config
    assert base.REMEMBER_COOKIE_DURATION == timedelta(days=30)
    assert base.REMEMBER_COOKIE_HTTPONLY is True
    assert base.REMEMBER_COOKIE_SAMESITE == "Lax"
    assert base.MAX_CONTENT_LENGTH == 256 * 1024
    assert config.ProductionConfig.SESSION_COOKIE_SECURE is True
    assert config.ProductionConfig.REMEMBER_COOKIE_SECURE is True


@pytest.mark.parametrize(
    "url, expected",
    [
        ("postgres://u:p@h:5432/db", "postgresql+psycopg://u:p@h:5432/db"),
        ("postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
        ("postgresql+psycopg://u@h/db", "postgresql+psycopg://u@h/db"),
        ("sqlite:///x.db", "sqlite:///x.db"),
        (None, "sqlite:///tapfire.db"),
        ("", "sqlite:///tapfire.db"),
    ],
)
def test_database_url(monkeypatch, url, expected):
    if url is None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL", url)
    assert config.database_url() == expected


def test_logout_drops_host_tokens(http, make_user):
    # The next person on this browser must not control a game the last user was hosting.
    log_in(http, make_user("ana"))
    with http.session_transaction() as session:
        session["host_tokens"] = [["123456", "secret"]]
    http.post("/logout")
    with http.session_transaction() as session:
        assert "host_tokens" not in session
