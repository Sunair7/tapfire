"""Production server settings, read by `gunicorn run:app` (see docs/DEPLOY.md)."""

import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
# Live games are in this process's memory: a second worker would not know the first one's
# games. Set here because some hosts raise the default through WEB_CONCURRENCY.
workers = 1
# Each connected phone or host screen holds one thread for as long as it is connected.
threads = 200
