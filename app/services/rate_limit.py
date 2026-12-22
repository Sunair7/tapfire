"""Rate limits for Socket.IO events. Flask-Limiter only sees HTTP routes.

Uses the same `limits` library and storage URI as Flask-Limiter, so moving
to Redis later is a change to RATELIMIT_STORAGE_URI only.
"""

from flask import current_app
from limits import parse, storage, strategies

JOIN_PER_SOCKET = parse("5/minute")
FAILED_CODE_PER_IP = parse("60/minute")  # a full room shares one IP
EVENT_PER_SOCKET = parse("5/second")

_limiter = None


def _get():
    global _limiter
    if _limiter is None:
        uri = current_app.config["RATELIMIT_STORAGE_URI"]
        # Fixed window: the memory storage never frees a moving window's keys (one per socket).
        _limiter = strategies.FixedWindowRateLimiter(storage.storage_from_string(uri))
    return _limiter


def _enabled():
    return current_app.config.get("RATELIMIT_ENABLED", True)


def hit(limit, *keys):
    """Count one event. False means over the limit."""
    return not _enabled() or _get().hit(limit, *keys)


def allowed(limit, *keys):
    """Check the limit without counting."""
    return not _enabled() or _get().test(limit, *keys)
