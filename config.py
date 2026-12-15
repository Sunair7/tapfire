"""App configuration, read from environment variables (.env in development)."""

import os
import re
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()

DEV_SECRET = "dev-insecure-change-me"


def database_url():
    # A relative SQLite path lands in the Flask instance folder: Flask-SQLAlchemy resolves it
    # there and creates the folder.
    url = os.environ.get("DATABASE_URL") or "sqlite:///tapfire.db"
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


class DevelopmentConfig(Config):
    pass


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    # In-memory: every create_app("testing") gets its own empty database. Flask-SQLAlchemy
    # gives it a StaticPool with check_same_thread off, so all threads share it.
    SQLALCHEMY_DATABASE_URI = "sqlite://"


CONFIGS = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
