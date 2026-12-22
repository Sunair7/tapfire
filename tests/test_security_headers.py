"""Security headers (docs/CONTRACT.md section 12) and the template rules the CSP relies on."""

import re
from pathlib import Path

import pytest
from conftest import log_in

import config
from app import create_app, socketio

POSTGRES = "postgresql+psycopg://nobody@localhost/never_opened"
TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


def test_every_page_sends_the_security_headers(http):
    for path in ("/", "/play", "/login", "/nope", "/static/js/common.js"):
        headers = http.get(path).headers
        csp = headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp and "unsafe" not in csp
        assert headers["X-Frame-Options"] == "SAMEORIGIN"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert "Strict-Transport-Security" not in headers  # plain HTTP on the LAN


def test_production_forces_https_and_secure_cookies(monkeypatch):
    monkeypatch.setattr(config.ProductionConfig, "SECRET_KEY", "a-real-secret" * 3)
    monkeypatch.setattr(config.ProductionConfig, "SQLALCHEMY_DATABASE_URI", POSTGRES)
    monkeypatch.setattr(config.ProductionConfig, "RATELIMIT_ENABLED", False)  # a shared global
    monkeypatch.setattr(socketio, "init_app", lambda *a, **k: None)
    client = create_app("production").test_client()
    resp = client.get("/play", base_url="http://localhost")
    assert resp.status_code == 302 and resp.headers["Location"] == "https://localhost/play"
    resp = client.get("/play", base_url="https://localhost")
    assert resp.status_code == 200
    assert "includeSubDomains" not in resp.headers["Strict-Transport-Security"]
    assert "Secure" in resp.headers["Set-Cookie"]


@pytest.mark.parametrize("path", sorted(TEMPLATES.rglob("*.html")), ids=lambda p: p.name)
def test_templates_have_nothing_the_csp_would_block(path):
    html = path.read_text(encoding="utf-8")
    assert not re.search(r"<style|\sstyle=|\son[a-z]+=", html)
    for tag in re.findall(r"<script[^>]*>", html):
        assert "src=" in tag or 'type="application/json"' in tag, tag


def test_an_oversized_body_gets_the_styled_error_page(http):
    resp = http.post("/login", data={"login": "x" * 300_000})
    assert resp.status_code == 413 and b"Tapfire" in resp.data


@pytest.mark.parametrize("key", [config.DEV_SECRET, "change-me", "short"])
def test_production_refuses_a_weak_secret_key(monkeypatch, key):
    monkeypatch.setattr(config.ProductionConfig, "SECRET_KEY", key)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app("production")


def test_the_example_env_file_has_a_key_that_production_refuses():
    text = (TEMPLATES.parents[1] / ".env.example").read_text(encoding="utf-8")
    assert len(re.search(r"^SECRET_KEY=(.*)$", text, re.M)[1]) < 32


@pytest.mark.parametrize("path", ["/quizzes/{}/edit", "/quizzes/{}/stats", "/history/{}"])
def test_an_id_too_long_for_the_database_is_404(http, make_user, path):
    client = log_in(http, make_user("ana"))
    assert client.get(path.format("9" * 25)).status_code == 404


def test_a_page_number_too_long_for_the_database_shows_a_page(http, make_user):
    client = log_in(http, make_user("ana"))
    for page in ("9" * 25, "-1", "0", "x"):
        assert client.get(f"/history?page={page}").status_code == 200


@pytest.mark.parametrize("body", [{"login": 5, "password": 7}, {"login": ["a"]}, ["a"], 3])
def test_login_and_signup_ignore_json(http, clean_db, body):
    for path in ("/login", "/signup"):
        assert http.post(path, json=body).status_code == 200


def test_nul_characters_never_reach_the_database(http, make_user):
    make_user("ana")
    assert http.get("/u/ana%00").status_code == 404
    assert http.post("/login", data={"login": "\0ana", "password": "x\0"}).status_code == 200


def test_production_refuses_sqlite(monkeypatch):
    monkeypatch.setattr(config.ProductionConfig, "SECRET_KEY", "a-real-secret" * 3)
    monkeypatch.setattr(config.ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite:///x.db")
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        create_app("production")


@pytest.mark.parametrize(
    ("hops", "forwarded", "seen"),
    [
        (0, "9.9.9.9", "127.0.0.1"),  # no proxy set: the header is a visitor's own claim
        (1, "9.9.9.9, 1.1.1.1", "1.1.1.1"),
        (2, "9.9.9.9, 1.1.1.1, 10.0.0.1", "1.1.1.1"),
        (2, "", "127.0.0.1"),
    ],
)
def test_the_visitors_address_comes_from_our_proxies_only(monkeypatch, hops, forwarded, seen):
    monkeypatch.setattr(config.TestingConfig, "PROXY_COUNT", hops)
    monkeypatch.setattr(socketio, "init_app", lambda *a, **k: None)
    client = create_app("testing").test_client()
    resp = client.get("/healthz", headers={"X-Forwarded-For": forwarded} if forwarded else {})
    assert resp.get_json() == {"ok": True, "ip": seen}
