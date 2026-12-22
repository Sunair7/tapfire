"""App configuration, read from environment variables (.env in development)."""

import os
import re
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()

DEV_SECRET = "dev-insecure-change-me"


def database_url(variable="DATABASE_URL", default="sqlite:///tapfire.db"):
    # A relative SQLite path lands in the Flask instance folder: Flask-SQLAlchemy resolves it
    # there and creates the folder.
    url = os.environ.get(variable) or default
    return re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", url)


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", DEV_SECRET)
    MAX_PLAYERS = int(os.environ.get("MAX_PLAYERS", "60"))
    PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
    RATELIMIT_STORAGE_URI = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_ENABLED = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # The host may leave the home page open for hours before clicking "Host".
    WTF_CSRF_TIME_LIMIT = None
    SQLALCHEMY_DATABASE_URI = database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    REMEMBER_COOKIE_DURATION = timedelta(days=30)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    MAX_CONTENT_LENGTH = 256 * 1024
    # Reverse proxies in front of the app. Each adds the address it saw to X-Forwarded-For. Too
    # low: all visitors share one rate limit. Too high: a visitor can fake an address.
    PROXY_COUNT = int(os.environ.get("PROXY_COUNT", "0"))


class DevelopmentConfig(Config):
    pass


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"
    # A hosted database drops idle connections: test each one before using it.
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    # In-memory: every create_app("testing") gets its own empty database. Flask-SQLAlchemy
    # gives it a StaticPool with check_same_thread off, so all threads share it.
    # TEST_DATABASE_URL runs the suite on PostgreSQL instead; it empties that database.
    SQLALCHEMY_DATABASE_URI = database_url("TEST_DATABASE_URL", "sqlite://")


CONFIGS = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
