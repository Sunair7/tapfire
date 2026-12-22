"""Security headers (docs/CONTRACT.md section 12) and the template rules the CSP relies on."""

import re
from pathlib import Path

import pytest

import config
from app import create_app, socketio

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
    monkeypatch.setattr(config.ProductionConfig, "SECRET_KEY", "a-real-secret")
    monkeypatch.setattr(config.ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite://")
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
