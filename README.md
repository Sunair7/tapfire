# Tapfire

A live quiz game for a room full of phones. The host puts a join code on the big screen, players join from their phones, answer timed questions, and a leaderboard updates after every round.

**Status:** Phase 5 of 6. Live games, accounts, a quiz editor with quiz and poll questions, game history with full reports, and progression: players with an account earn XP, levels, badges and a daily streak, shown on a public profile and a monthly leaderboard. Anonymous players can keep a game's XP by signing up afterwards. Hosts get statistics for each quiz across all its games. Deployment comes in Phase 6.

Built with Flask, Flask-SocketIO, vanilla JavaScript and plain CSS. No front-end framework, no build step.

## Run it locally (Windows PowerShell)

Needs Python 3.12 or 3.13.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
flask db upgrade
python scripts/seed_data.py
python run.py
```

`flask db upgrade` creates the SQLite database in `instance/`. `seed_data.py` adds a `demo` account with five quizzes, plus 8 demo players (ava, ben, cleo, dmitri, esme, finn, gia, hugo) and 10 games this month so the leaderboard and profiles have something to show. They all share one password, printed once unless you set `SEED_PASSWORD` in `.env`.

The server prints two addresses:

- **This computer:** open `http://localhost:5000`. Click **Host the demo quiz**, or sign up (or log in as `demo`) and host one of your own quizzes from **My quizzes**. That tab is the host screen.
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

This works with any quiz, including your own: the bots learn each answer when it is revealed and check their own points. `WARN` lines mean a question reached a bot late (a busy laptop or Wi-Fi); `FAIL` lines are real problems.

## How it works

- The server owns the timer, the scoring and the correct answers. Phones never see the answer before the reveal.
- Scoring: a correct answer earns between half and all of the question's points, depending on speed. A wrong answer earns 0.
- A question can be a poll: no right answer, no points, live vote bars on the big screen, and results on the phones when it closes. Polls never affect XP, streaks, badges or accuracy. A game made only of polls ends with a thank-you screen instead of a podium.
- Live game state is in memory, in one module (`app/services/game_state.py`), so the app runs as a single process.
- When a game ends, its results are written to the database in one batch (after players see the final screen). The saved game keeps a copy of the quiz, so editing or deleting the quiz later never changes old reports. Only games hosted while logged in are saved.
- XP: 10 to 20 per correct answer (faster is more), +5 for each answer from the 3rd in a row, +10 for taking part, and +30/+20/+10 for the top 3 when at least 3 played. It never depends on the points a host sets. Level L takes `50 x L x (L - 1)` XP in total. Hosts earn nothing in their own games, and one account can join a game only once.
- Badges: First Win, On Fire (5 in a row), Speed Demon (3 correct answers under 2 seconds), Perfect Game, Regular (10 games). The rules live in `app/services/progression.py` and nowhere else.

See [docs/CONTRACT.md](docs/CONTRACT.md) for every event, payload and rule, and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the diagrams.

## Project layout

```
app/
  __init__.py          app factory, extensions, error pages
  sockets.py           Socket.IO events and the question timer
  models.py            database tables
  auth.py              sign up, log in, log out
  routes/game.py       home, host and player pages, QR code
  routes/quiz.py       My quizzes, the quiz editor and quiz statistics
  routes/history.py    game history, reports, CSV export
  routes/profile.py    profiles, monthly leaderboard, XP claims
  services/
    game_state.py      live games: players, answers, standings
    scoring.py         points for one answer
    history.py         saving games, reports, XP awards, profile and quiz stats
    progression.py     XP, levels, badges, daily streaks (pure rules)
    quiz_rules.py      quiz validation for the editor
    moderation.py      nickname rules and profanity filter
    rate_limit.py      limits for Socket.IO events
  data/demo_quiz.py    the built-in quiz
  i18n/en.json         every user-facing string
  templates/           Jinja pages (base, home, host, player, error)
  static/              CSS, JS, logo; ZzFX vendored in js/vendor
migrations/            database migrations (Flask-Migrate)
scripts/seed_data.py   demo accounts, quizzes, players and games
scripts/simulate_players.py   bot players for load tests and demos
tests/                 pytest suite
docs/                  contract and architecture
config.py, run.py
```
