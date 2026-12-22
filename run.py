"""Development entry point: `python run.py`. Production runs `gunicorn run:app`, set up in
gunicorn.conf.py (see docs/DEPLOY.md)."""

import os

from app import create_app, socketio
from app.routes.game import lan_ip

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    print(f"\n  Tapfire is running.\n  This computer:  http://localhost:{port}")
    if host == "0.0.0.0":
        print(f"  Phones on the same Wi-Fi:  http://{lan_ip()}:{port}\n")
    # allow_unsafe_werkzeug: Werkzeug is fine for local play; production uses gunicorn.
    socketio.run(app, host=host, port=port, debug=app.debug, allow_unsafe_werkzeug=True)
