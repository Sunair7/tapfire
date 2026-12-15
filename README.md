# Tapfire

A live quiz game for a room full of phones. The host puts a join code on the big screen, players join from their phones, answer timed questions, and a leaderboard updates after every round.

**Status:** Phase 1 of 6. One built-in quiz, playable end to end. Accounts, a quiz editor, XP and polls come in later phases.

Built with Flask, Flask-SocketIO, vanilla JavaScript and plain CSS. No front-end framework, no build step.

## Run it locally (Windows PowerShell)

Needs Python 3.12 or 3.13.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
python run.py
```

The server prints two addresses:

- **This computer:** open `http://localhost:5000`, click **Host the demo quiz**. That tab is the host screen.
- **Phones on the same Wi-Fi:** scan the QR code on the host screen, or open the printed `http://<your-LAN-IP>:5000/play`.

If a phone cannot connect, Windows Firewall is usually blocking Python. Allow it on **private** networks when Windows asks, and make sure your Wi-Fi is set to *Private*, not *Public*.

## Test it

```powershell
pytest
```

With the server running, in a second terminal (venv activated):

```powershell
python scripts/simulate_players.py --bots 40
```

This creates a game, plays the whole quiz with 40 bots and checks every score. It prints `PASS` or the mismatches.

To fill a game you host in the browser with bots for a demo:

```powershell
python scripts/simulate_players.py --code 123456 --bots 30
```

## How it works

- The server owns the timer, the scoring and the correct answers. Phones never see the answer before the reveal.
- Scoring: a correct answer earns between half and all of the question's points, depending on speed. A wrong answer earns 0.
- Live game state is in memory, in one module (`app/services/game_state.py`), so the app runs as a single process.

See [docs/CONTRACT.md](docs/CONTRACT.md) for every event, payload and rule, and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the diagrams.

## Project layout

```
app/
  __init__.py          app factory, extensions, error pages
  sockets.py           Socket.IO events and the question timer
  routes/game.py       home, host and player pages, QR code
  services/
    game_state.py      live games: players, answers, standings
    scoring.py         points for one answer
    moderation.py      nickname rules and profanity filter
    rate_limit.py      limits for Socket.IO events
  data/demo_quiz.py    the built-in quiz
  i18n/en.json         every user-facing string
  templates/           Jinja pages (base, home, host, player, error)
  static/              CSS, JS, logo; ZzFX vendored in js/vendor
scripts/simulate_players.py   bot players for load tests and demos
tests/                 pytest suite
docs/                  contract and architecture
config.py, run.py
```
