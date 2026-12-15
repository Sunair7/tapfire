"""App configuration, read from environment variables (.env in development)."""

import os

from dotenv import load_dotenv

load_dotenv()

DEV_SECRET = "dev-insecure-change-me"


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


class DevelopmentConfig(Config):
    pass


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False


CONFIGS = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
