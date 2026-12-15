# Tapfire contract

The single source of truth shared by every part of the code. If code and this file disagree, the code is wrong. Change this file first, then the code.

## 1. File ownership

| Owner | Files |
|---|---|
| Lead | `run.py`, `app/i18n/__init__.py`, `app/data/**`, `app/services/` (except `quiz_rules.py`), `app/routes/game.py`, `app/sockets.py`, `scripts/simulate_players.py`, `docs/**`, `requirements*.txt`, `README.md` |
| Backend | `config.py`, `app/__init__.py`, `app/models.py`, `app/forms.py`, `app/auth.py`, `app/routes/quiz.py`, `app/routes/history.py`, `app/services/quiz_rules.py`, `app/services/history.py`, `migrations/**`, `scripts/seed_data.py`, `.env.example` |
| Frontend | `app/templates/**`, `app/static/**` (except vendored files in `app/static/js/vendor/`), `app/i18n/en.json` |
| Tests | `tests/**` |

Nobody edits another owner's files. Report a needed change to the lead instead.

## 2. HTTP routes and templates

| Method and path | Template | Context variables | Notes |
|---|---|---|---|
| `GET /` | `home.html` | none | Join form (links to `/play?code=`) and a "host demo quiz" form that POSTs to `/host` |
| `POST /host` | none | none | CSRF-protected, 10/min per IP. Creates a game, stores the host token in the session, redirects to `/host/<code>` |
| `GET /host/<code>` | `host/game.html` | `code`, `join_url`, `join_url_display`, `qr_svg` (safe SVG markup), `quiz_title`, `total_questions`, `max_players` | 404 if the game is gone, 403 if this browser is not the host |
| `GET /play` | `player/play.html` | `prefill_code` (`""` or 6 digits) | Optional `?code=` query |
| errors 403/404/429/500 | `error.html` | `status`, `message_key` | `message_key` is an i18n key |

Jinja globals available in every template:

- `t(key, **vars)`: looks up `app/i18n/en.json`, fills `{name}` placeholders.
- `i18n_strings`: the whole strings dict. `base.html` embeds it as `<script id="i18n-strings" type="application/json">{{ i18n_strings|tojson }}</script>` so JS can translate.
- `csrf_token()`: from Flask-WTF. Every POST form includes `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`.

`base.html` blocks: `title`, `body_class`, `content`, `scripts`.

### Third-party front-end assets

| Asset | Tag |
|---|---|
| Socket.IO client 4.8.4 | `<script src="https://cdn.jsdelivr.net/npm/socket.io-client@4.8.4/dist/socket.io.min.js" integrity="sha384-fBrXvbDtHoeKWJ/hcA6M+YGueiDW+h45I7V6F2kD1S8bOkrF9rZYPLVkCR6BLR/1" crossorigin="anonymous"></script>` |
| canvas-confetti 1.9.4 (host page only) | `<script src="https://cdn.jsdelivr.net/npm/canvas-confetti@1.9.4/dist/confetti.browser.js" integrity="sha384-bopE5cbMjKUprmGnIRk2UdvCnHImrRLCtNW2uR6oDYqO+o3XWJeuIrWWxDzeDgNW" crossorigin="anonymous"></script>` exposes `window.confetti` |
| ZzFX 1.4.0 (MIT) | Vendored at `app/static/js/vendor/zzfx.js`. ES module: `import { zzfx, ZZFX } from './vendor/zzfx.js'`. Its `AudioContext` starts suspended: call `ZZFX.audioContext.resume()` on the first user gesture. |
| Fonts | Google Fonts: Bricolage Grotesque 800, Figtree 400/600/700 |

## 3. Socket.IO events

Default namespace `/`. Rooms: `game:<code>` (host and players), `host:<code>` (host sockets only).

**Acks.** Every client-to-server event is sent with an acknowledgement callback. The ack payload is always either `{"ok": true, ...}` or `{"ok": false, "error": "<error_code>"}`.

### Client to server

| Event | Sender | Payload | Ack on success |
|---|---|---|---|
| `host_join` | host | `{code}` | `{ok, state: HostState}` |
| `start` | host | `{}` | `{ok}`. Needs status `lobby` and at least 1 connected player |
| `reveal` | host | `{}` | `{ok}`. Ends the open question early. Needs status `question` |
| `next` | host | `{}` | `{ok}`. Needs status `results`. Sends the next `question`, or `game_over` after the last one |
| `end` | host | `{}` | `{ok}`. Any status except `ended`. Sends `game_over` |
| `kick` | host | `{player_id}` | `{ok}` |
| `join` | player | `{code, nickname}` | `{ok, player_id, token, nickname, state: PlayerState}` |
| `rejoin` | player | `{code, token}` | `{ok, player_id, token, nickname, state: PlayerState}` |
| `answer` | player | `{q, choice}` | `{ok}`. Never says whether the answer is correct |

The server identifies the sender by socket, never by an id in the payload. Host events check the host token stored in the Flask session by `POST /host`.

### Server to client

| Event | Room | Payload |
|---|---|---|
| `lobby_update` | `game:<code>` | `LobbyPayload` |
| `question` | `game:<code>` | `QuestionPayload` |
| `answer_count` | `host:<code>` | `{answered, eligible}`. Sent after each answer, and whenever players join, leave, rejoin or are kicked during a question |
| `results` | `game:<code>` | `ResultsPayload` |
| `game_over` | `game:<code>` | `GameOverPayload` |
| `kicked` | that player's socket | `{}`. The server then disconnects it; the token stops working |
| `game_saved` | `host:<code>` | `{"report_url": "/history/12"}`. Sent after `game_over` once the results are in the database (Phase 3). Never sent for games that are not saved |

A successful `rejoin` disconnects any older socket of the same player (another tab, or a half-dead connection), so only one socket speaks for a player.

### Payload shapes

`q` is the 0-based question index (`-1` in the lobby). Times are integers in milliseconds.

```jsonc
// LobbyPayload
{"players": [{"id": "a1b2c3d4", "nickname": "Ana", "connected": true}], "count": 1, "max": 60}
// count = connected players

// QuestionPayload. Never contains the correct answer.
{"q": 0, "total": 5, "text": "What does HTML stand for?",
 "options": ["...", "...", "...", "..."], "time_limit_ms": 20000, "remaining_ms": 19987, "points": 1000}

// Standing
{"id": "a1b2c3d4", "nickname": "Ana", "score": 1840, "rank": 1,
 "last_points": 940, "last_correct": true, "answered_last": true,
 "correct_count": 2, "connected": true}

// ResultsPayload. Sent only after the question closes.
{"q": 0, "total": 5, "is_last": false, "correct": [2], "counts": [3, 1, 10, 0],
 "answered": 14, "eligible": 15, "standings": [/* Standing, sorted by rank, all players */]}

// GameOverPayload
{"total": 5, "standings": [/* Standing, sorted by rank */]}

// HostState
{"status": "lobby|question|results|ended", "code": "123456", "q": -1, "total": 5,
 "quiz_title": "Tech & Web Trivia", "lobby": LobbyPayload,
 "saves_history": true,                 // false when the host was not logged in: show a hint on the final screen
 "report_url": "/history/12"|null,      // set once saved, so a reconnecting host still gets the link
 "question": QuestionPayload|null,      // status == question or results (lets a reconnecting host redraw the options)
 "answer_count": {"answered": 0, "eligible": 3}|null,  // status == question
 "results": ResultsPayload|null,        // status == results
 "final": GameOverPayload|null}         // status == ended

// PlayerState
{"status": "lobby|question|results|ended", "q": -1, "total": 5, "score": 0,
 "answered": false,                      // already answered the open question
 "question": QuestionPayload|null,       // only if open, this player is eligible and has not answered
 "results": ResultsPayload|null,         // status == results
 "final": GameOverPayload|null}          // status == ended
```

### Error codes

| Code | When |
|---|---|
| `invalid` | Malformed payload: not an object, `code` not 6 digits, `q` or `choice` not an integer, `player_id` not a string, or a socket that is already in a game sending `join` |
| `rate_limited` | Too many events |
| `game_not_found` | No live game with that code |
| `game_full` | Lobby at `MAX_PLAYERS` |
| `game_over` | Joining an ended game |
| `nickname_invalid` | Fails length or character rules |
| `nickname_taken` | Same nickname already in this game (case-insensitive) |
| `nickname_blocked` | Fails the profanity filter |
| `token_invalid` | Rejoin token unknown, or player was kicked |
| `not_joined` | Player event from a socket that has not joined |
| `not_open` | No open question, or the player joined after it opened |
| `wrong_question` | `q` is not the open question |
| `invalid_choice` | `choice` is not a valid option index |
| `duplicate` | Already answered this question |
| `late` | Past deadline plus grace |
| `not_host` | Host event without a valid host token |
| `bad_state` | Host action not allowed in the current status, e.g. `start` with no players |
| `player_not_found` | `kick` with an unknown id |

### Client rules

- The player page stores `{code, token, player_id, nickname}` in `localStorage` key `tapfire.player`. On page load, and on every socket reconnect, it sends `rejoin` if a stored entry matches. On an error ack it clears the entry and shows the join form.
- The host page sends `host_join` on every socket `connect` (first connect and reconnects) and rebuilds its screen from `HostState`.
- Drop any ack or event whose `q` is lower than the question already shown. Acks can arrive after `results`.
- The timer is display only: local deadline = `performance.now() + remaining_ms`. The server decides when a question closes.
- Insert server and user text with `textContent`, never `innerHTML`.

## 4. Game rules

| Rule | Value |
|---|---|
| Join code | 6 digits, string, unique among live games |
| Nickname | Unicode NFKC, trimmed, inner whitespace collapsed, 2 to 16 chars of letters, digits, `_`, `-`, space. No invisible filler characters. Unique per game ignoring case. Checked by better-profanity as typed, with digits, `_` and `-` removed, and with single letters separated by spaces joined up ("b a d"). Spaces between real words are kept, so "Ana L" is allowed |
| Lobby size | `MAX_PLAYERS`, default 60 |
| Scoring | Correct: `floor(points * (1 - t / (2 * T)) + 0.5)`, where `t` = server receive time minus question start, clamped to `[0, T]`, and `T` = time limit. Wrong or no answer: 0 |
| Grace | Answers accepted until deadline + 500 ms. The question closes then, or as soon as every eligible connected player has answered, or when the host sends `reveal` |
| Ranking | Score descending, then total ms of correct answers ascending, then join order. Equal score and ms share a rank |
| Late join | Allowed until the game ends. A late player can answer from the next question on |
| Rate limits | `join`: 5/min per socket. Failed code lookups through `join`, `rejoin` or `host_join`: 20/min per IP. Any event: 5/s per socket. `POST /host`: 10/min per IP |
| Cleanup | A game is purged 30 min after it ends, or after 2 h without activity. Checked whenever a game is created |

Answer option index to shape and colour, fixed everywhere: `0` triangle, `1` circle, `2` square, `3` diamond.

## 5. i18n

- All user-facing text lives in `app/i18n/en.json`: flat dotted keys (`"host.start": "Start game"`), placeholders as `{name}`.
- Every error code above has a key `error.<code>`. `error.html` also uses `error.not_found_page`, `error.forbidden_page`, `error.rate_limited_page`, `error.server_page`.

## 6. Design tokens

Defined once in `app/static/css/app.css` on `:root`.

```css
--bg: #0D0E17;          --surface: #171926;     --surface-2: #212436;   --border: #2E3248;
--text: #F5F6FA;        --text-muted: #A6ABC4;  --text-on-color: #0D0E17;
--brand: #FF6A3D;       --brand-2: #FFB547;
--ans-0: #FFD23F; /* triangle */   --ans-1: #FF7AB6; /* circle */
--ans-2: #3EC6FF; /* square */     --ans-3: #45E0A0; /* diamond */
--success: #3DDC84;     --danger: #FF4D5E;
--font-display: "Bricolage Grotesque", system-ui, sans-serif;
--font-body: "Figtree", system-ui, sans-serif;
--radius-sm: 10px;      --radius: 18px;         --radius-lg: 28px;
--shadow-sm: 0 2px 8px rgb(0 0 0 / .25);
--shadow: 0 12px 32px rgb(0 0 0 / .35);
--focus-ring: 0 0 0 3px var(--bg), 0 0 0 6px var(--brand-2);
--ease-out: cubic-bezier(.2, .8, .2, 1);
--dur-fast: 150ms;      --dur: 300ms;           --dur-slow: 600ms;
```

Text on answer colours and on `--brand` uses `--text-on-color`. Under `prefers-reduced-motion: reduce`, durations become near zero and confetti is off.

## 7. Database models (planned, Phase 2 onward)

Phase 1 keeps everything in memory. Tables are created in the phase that first needs them.

| Table | Columns |
|---|---|
| `users` | id, username (unique), email (unique), password_hash, xp, level, daily_streak, last_played_on, created_at |
| `quizzes` | id, owner_id → users, title, description, category, is_public, created_at, updated_at |
| `questions` | id, quiz_id → quizzes, position, type (`mc`, `tf`, `multi`, `text`, `poll`), text, options (JSON list), correct (JSON: list of indexes, or accepted strings for `text`, null for `poll`), time_limit, points, image_url |
| `game_sessions` | see section 9 |
| `participants` | see section 9 |
| `answers` | see section 9 |
| `badges` | id, code (unique), name, description, icon |
| `user_badges` | id, user_id, badge_id, awarded_at, unique (user_id, badge_id) |
| `reports` | id, quiz_id, reporter_id (nullable), reason, created_at, resolved |

`category` holds a category id from the list in section 8 (default `general`).

Live answers stay in memory and are written in one batch at `game_over`.

## 8. Phase 2: accounts and quizzes

### Extensions and config

- `app/__init__.py` defines `db = SQLAlchemy()`, `migrate = Migrate()`, `login_manager = LoginManager()` next to `socketio`, `csrf`, `limiter`.
- `SQLALCHEMY_DATABASE_URI` comes from `DATABASE_URL`. A `postgres://` or `postgresql://` URL is rewritten to `postgresql+psycopg://`. Without `DATABASE_URL`: SQLite at `<instance folder>/tapfire.db`.
- `REMEMBER_COOKIE_DURATION` 30 days, `REMEMBER_COOKIE_HTTPONLY`, `REMEMBER_COOKIE_SAMESITE="Lax"`, secure in production. `MAX_CONTENT_LENGTH` 256 KB.
- Logged-out users who open a login-only page are redirected to `/login?next=<path>`. `next` is followed only if it is a relative path on this site.
- `.env` sets `FLASK_APP=run.py`, so `flask db upgrade` works.

### Models (`app/models.py`)

| Model | Columns and helpers |
|---|---|
| `User` (`UserMixin`) | `id`, `username` (≤20, unique ignoring case), `email` (≤254, stored lowercase, unique), `password_hash`, `xp=0`, `level=1`, `daily_streak=0`, `last_played_on` (date, nullable), `created_at` (UTC). `set_password(pw)`, `check_password(pw)` with Werkzeug scrypt. `quizzes` relationship |
| `Quiz` | `id`, `owner_id` → users (cascade delete), `title`, `description=""`, `category="general"` (a category id, ≤20 chars), `is_public=False`, `created_at`, `updated_at`. `questions` ordered by `position`, cascade delete-orphan. Property `question_count`. Method `to_game_dict()` returns the same shape as `DEMO_QUIZ`: `{"title", "questions": [{"text", "options", "correct", "time_limit", "points"}]}` |
| `Question` | `id`, `quiz_id` → quizzes (cascade delete), `position` (0-based), `type="mc"`, `text`, `options` (JSON list of str), `correct` (JSON list of int), `time_limit` (seconds), `points`, `image_url` (nullable, unused yet) |

Phase 2 creates only these three tables, through one Flask-Migrate migration.

### Pages

| Method and path | Template | Context | Notes |
|---|---|---|---|
| `GET/POST /signup` | `auth/signup.html` | `form` (fields `username`, `email`, `password`) | On success: logs in, flashes `flash.signed_up`, redirects to `/quizzes`. 10/min per IP on POST |
| `GET/POST /login` | `auth/login.html` | `form` (fields `login`, `password`, `remember`) | `login` is a username or email. Wrong details → `auth.error.login_failed` as a form-level error (`form.form_errors`). 10/min per IP on POST |
| `POST /logout` | none | none | CSRF form. Flashes `flash.logged_out`, redirects to `/` |
| `GET /quizzes` | `quiz/list.html` | `quizzes` (current user's, newest `updated_at` first) | Login required |
| `GET /quizzes/new` | `quiz/edit.html` | `quiz=None`, `quiz_data=None`, `editor_config` | Login required |
| `GET /quizzes/<id>/edit` | `quiz/edit.html` | `quiz`, `quiz_data`, `editor_config` | Owner only, else 404 |
| `POST /quizzes` | JSON | | Create. Body: `QuizData` without ids. 201 `{"ok": true, "id", "edit_url", "quiz": QuizData}` (with the new ids) or 400 `{"ok": false, "errors": [QuizError]}` |
| `POST /quizzes/<id>` | JSON | | Update, owner only (else 404). Body: `QuizData`; questions with an `id` update that question, without one are added, missing ones are deleted. 200 `{"ok": true, "id", "edit_url", "quiz": QuizData}` or 400 |
| `POST /quizzes/<id>/delete` | none | | Owner only. Flashes `flash.quiz_deleted`, redirects to `/quizzes` |
| `POST /quizzes/<id>/host` | none | | Lead's `routes/game.py`. Owner only. Copies `quiz.to_game_dict()` into a new live game, redirects to `/host/<code>`. 10/min per IP |

JSON requests send the CSRF token in the `X-CSRFToken` header. A JSON request from a logged-out user gets 401 `{"ok": false, "errors": [{"path": "", "code": "login_required"}]}` instead of a redirect, also when its CSRF token fails. A logged-in JSON request with a stale CSRF token gets 400 `{"ok": false, "errors": [{"path": "", "code": "csrf"}], "csrf_token": "<fresh>"}`; the editor retries once with it. JSON saves are limited to 60/min per IP. A logged-out POST to a login-only page redirects to `/login?next=/quizzes`, since POST-only URLs can't be reopened after login. `base.html` exposes it as `<meta name="csrf-token" content="{{ csrf_token() }}">`.

```jsonc
// QuizData (editor <-> server). `quiz_data` in the template is this dict, with ids.
{"id": 12, "title": "Space Trivia", "description": "", "category": "science",
 "questions": [{"id": 40, "text": "Closest star?", "options": ["Sun", "Sirius"],
                "correct": [0], "time_limit": 20, "points": 1000}]}

// QuizError: `path` points at the bad field, `code` maps to the i18n key quiz.error.<code>
{"path": "questions.2.options.1", "code": "option_length"}

// editor_config
{"categories": ["general", "science", "history", "geography", "sports", "tech", "math", "video_games", "tv_movies", "music", "pop_culture", "books", "art", "food_drink", "nature", "current_events", "everyday_life", "language", "other"],
 "time_limits": [5, 10, 15, 20, 30, 45, 60, 90, 120], "points": [500, 1000, 2000],
 "limits": {"title": [3, 80], "description": [0, 300], "question": [1, 200], "option": [1, 80],
            "options": [2, 4], "questions": [1, 50]}}
```

### Quiz rules (`app/services/quiz_rules.py`, pure, no Flask)

`validate_quiz(data, existing_ids=()) -> (clean, errors)`. Strings are trimmed before length checks. Error codes (paths in brackets):

| Code | Rule |
|---|---|
| `login_required` | (401 only) the user is no longer logged in |
| `csrf` | (400, from the CSRF check) stale token; the response carries `csrf_token` |
| `invalid` | Body or a field has the wrong type, or a question `id` is not one of this quiz's (`existing_ids`) |
| `title_length` | `title` 3–80 chars |
| `description_length` | `description` ≤300 |
| `category_invalid` | not one of the category ids in `editor_config.categories` |
| `questions_count` | 1–50 questions. When it fails, the questions themselves are not checked |
| `question_length` (`questions.N.text`) | 1–200 |
| `options_count` (`questions.N.options`) | 2–4 options |
| `option_length` (`questions.N.options.M`) | 1–80 |
| `option_duplicate` (`questions.N.options.M`) | same text as an earlier option, ignoring case |
| `correct_invalid` (`questions.N.correct`) | exactly one valid option index |
| `time_limit_invalid` | not in the time-limit list |
| `points_invalid` | not in the points list |

### Account rules

| Field | Rule | Error key |
|---|---|---|
| username | 3–20 of `A–Z a–z 0–9 _` | `auth.error.username_format` |
| | unique ignoring case | `auth.error.username_taken` |
| | passes `moderation.is_blocked` | `auth.error.username_blocked` |
| email | valid format (`email-validator`, no DNS check), stored lowercase | `auth.error.email_invalid` |
| | unique | `auth.error.email_taken` |
| password | 8–128 chars | `auth.error.password_length` |
| | not equal to username or email (ignoring case) | `auth.error.password_same` |

### Strings the backend uses (the frontend adds them to `en.json` with this text)

| Key | Text |
|---|---|
| `auth.error.username_format` | Use 3 to 20 letters, numbers or underscores. |
| `auth.error.username_taken` | That username is taken. |
| `auth.error.username_blocked` | Please pick a different username. |
| `auth.error.email_invalid` | Enter a valid email address. |
| `auth.error.email_taken` | An account with that email already exists. |
| `auth.error.password_length` | Use 8 to 128 characters. |
| `auth.error.password_same` | Your password can't be your username or email. |
| `auth.error.login_failed` | Wrong username or password. |
| `flash.signed_up` | Welcome to Tapfire, {username}! |
| `flash.logged_in` | Welcome back, {username}. |
| `flash.logged_out` | You're logged out. |
| `flash.login_required` | Log in to continue. |
| `flash.quiz_deleted` | Quiz deleted. |
| `category.general` | General |
| `category.science` | Science |
| `category.history` | History |
| `category.geography` | Geography |
| `category.sports` | Sports |
| `category.tech` | Tech |
| `category.math` | Math |
| `category.video_games` | Video Games |
| `category.tv_movies` | TV & Movies |
| `category.music` | Music |
| `category.pop_culture` | Pop Culture |
| `category.books` | Books |
| `category.art` | Art |
| `category.food_drink` | Food & Drink |
| `category.nature` | Nature & Animals |
| `category.current_events` | Current Events |
| `category.everyday_life` | Everyday Life |
| `category.language` | Language |
| `category.other` | Other |

Flash categories: `success`, `info`, `error`. Messages arrive already translated.

## 9. Phase 3: game history and the host dashboard

Decided by the lead while the user was away (2026-12-15); the user reviews them after the phase.

1. A game is saved when it ends (last question or host "End game") if the host was logged in when they pressed Host and at least one question was opened. Games hosted while logged out are not saved; their final screen says so.
2. The save is one batch write in the `next`/`end` socket handler, right after `game_over` is sent, so players never wait for the database. Then `game_saved` goes to the host.
3. The saved game keeps a full copy of the quiz (`quiz_snapshot`). Editing or deleting the quiz later never changes a report. Deleting a quiz keeps its games (`quiz_id` becomes null).
4. Players who are logged in on their phone are linked to their account (`participants.user_id`). Phase 4 uses this for XP; nothing shows it to players yet.
5. Only the host sees a game's report. Reports are kept until the host deletes them.
6. Kicked players are not saved.

### Live game additions (`app/services/game_state.py`, lead)

- `create_game(quiz, max_players, now, host_user_id=None, quiz_id=None)`. `Game.host_user_id`, `Game.quiz_id`, `Game.started_at` (UTC `datetime`, set by `start()`), `Game.report_url` (set by the socket layer after saving).
- `Game.add_player(raw_nickname, sid, now, user_id=None)`. `Player.user_id`, `Player.joined_at` (UTC `datetime`).
- Game question dicts may carry `"id"` (the `questions.id` row it came from; absent or null for the demo quiz). It is never sent to clients.
- `Game.record()` returns `GameRecord`, or None if the game should not be saved (no host user, or no question opened):

```jsonc
// GameRecord (plain Python values; datetimes are timezone-aware UTC)
{"code": "123456", "quiz_id": 4, "host_user_id": 1, "title": "Space Trivia",
 "questions": [{"id": 40, "text": "...", "options": ["a", "b"], "correct": [0], "time_limit": 20, "points": 1000}],
 "questions_played": 5,        // questions opened; less than len(questions) if the host ended early
 "started_at": datetime, "ended_at": datetime,
 "players": [                  // in final rank order, same ranks as GameOverPayload
   {"nickname": "Ana", "user_id": 7, "score": 3450, "rank": 1, "correct_count": 4, "joined_at": datetime,
    "first_q": 0,              // first question this player could answer (late joiners start later)
    "answers": [{"q": 0, "choice": 1, "correct": true, "time_ms": 4880, "points": 878}]}]}
```

### Models (`app/models.py`, backend)

| Model (table) | Columns |
|---|---|
| `GameSession` (`game_sessions`) | `id`, `quiz_id` → quizzes (nullable, set to null when the quiz is deleted), `host_id` → users (cascade delete), `join_code` (6), `status` (`ended` for now), `title` (≤80), `quiz_snapshot` (JSON list of question dicts as in GameRecord), `question_count`, `questions_played`, `player_count`, `started_at`, `ended_at`. `participants` ordered by rank then id, cascade delete-orphan |
| `Participant` (`participants`) | `id`, `session_id` → game_sessions (cascade delete), `user_id` → users (nullable), `nickname` (≤16), `score`, `rank`, `correct_count`, `first_question` (= `first_q`), `xp_earned=0`, `joined_at`. `answers` cascade delete-orphan |
| `GameAnswer` (`answers`) | `id`, `participant_id` → participants (cascade delete), `question_index` (position in the snapshot), `question_id` (plain integer, **not** a foreign key: reports outlive quiz edits), `choice` (JSON), `correct`, `time_taken_ms`, `points_awarded` |

`Quiz.to_game_dict()` adds `"id"` to each question. One new migration adds the three tables.

### Service (`app/services/history.py`, backend)

- `save_game(record) -> GameSession` adds and commits everything in one transaction.
- `build_report(game_session) -> Report` (below), computed from the saved rows.
- `csv_rows(game_session) -> list[list[str]]`, header row first.
- `host_stats(user_id) -> {"quizzes", "games", "players"}` (players = sum of `player_count`).
- `play_counts(user_id) -> {quiz_id: {"count", "last_played"}}`.

```jsonc
// Report
{"summary": {"players": 6, "questions_played": 5, "question_count": 5, "avg_score": 1950, "accuracy": 62},
 "standings": [{"rank": 1, "nickname": "Ana", "score": 3450, "correct_count": 4, "answered": 5,
                "accuracy": 80, "avg_ms": 4300, "has_account": true}],
 "questions": [{"index": 0, "text": "...", "options": ["a", "b"], "correct": [0], "time_limit": 20, "points": 1000,
                "counts": [4, 1], "no_answer": 1, "answered": 5, "correct_pct": 67, "avg_ms": 5100}],
 "hardest": 3}   // index of the played question with the lowest correct_pct (ties: earliest), among
                 // questions at least one player could answer; null if there is none. A question that
                 // players could answer but nobody did counts, at 0%
```

Percentages are whole numbers (rounded half up). A percentage or average with nothing to divide by (no players, or a player who joined during the last question played) is null, and pages show "–". `accuracy` = correct answers / questions the player could answer (from their first question to `questions_played`), as a percentage. `avg_ms` averages all of that player's answers (null if none). `correct_pct` = correct answers / players who could answer that question (joined before it). Questions after `questions_played` are listed with `"played": false` and no stats.

### Pages (`app/routes/history.py`, backend; all login required, other hosts' games are 404)

| Method and path | Template | Context |
|---|---|---|
| `GET /history` | `history/list.html` | `page` (Flask-SQLAlchemy pagination of the user's `GameSession`s, newest `ended_at` first, 20 per page, `?page=N`) |
| `GET /history/<id>` | `history/report.html` | `game` (GameSession), `report` (Report) |
| `GET /history/<id>/results.csv` | none | `text/csv`, `attachment; filename="tapfire-<join_code>-<YYYY-MM-DD>.csv"`. Columns: rank, nickname, score, correct, answered, accuracy %, average answer time (s). Cells starting with `=`, `+`, `-` or `@` get a leading `'` (spreadsheet formula injection) |
| `POST /history/<id>/delete` | none | Flashes `flash.game_deleted`, redirects to `/history` |

`GET /quizzes` (`quiz/list.html`) also gets `stats` (host_stats), `recent_games` (latest 5 GameSessions) and `play_counts`. The site header gets a "History" link for logged-in users.

### Strings the backend uses

| Key | Text |
|---|---|
| `flash.game_deleted` | Game report deleted. |
| `csv.rank` | Rank |
| `csv.nickname` | Nickname |
| `csv.score` | Score |
| `csv.correct` | Correct |
| `csv.answered` | Answered |
| `csv.accuracy` | Accuracy (%) |
| `csv.avg_time` | Average answer time (s) |
