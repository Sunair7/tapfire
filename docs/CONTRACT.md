# Tapfire contract

The single source of truth shared by every part of the code. If code and this file disagree, the code is wrong. Change this file first, then the code.

## 1. File ownership

| Owner | Files |
|---|---|
| Lead | `config.py`, `run.py`, `app/__init__.py`, `app/i18n/__init__.py`, `app/data/**`, `app/services/**`, `app/routes/**`, `app/sockets.py`, `app/models.py`, `app/auth.py`, `scripts/**`, `docs/**`, `requirements*.txt`, `.env.example`, `README.md` |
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
| `game_sessions` | id, quiz_id, host_id → users, join_code, status (`lobby`, `active`, `ended`), started_at, ended_at |
| `participants` | id, session_id, user_id (nullable), nickname, score, xp_earned, joined_at |
| `answers` | id, participant_id, question_id, choice (JSON), correct, time_taken_ms, points_awarded |
| `badges` | id, code (unique), name, description, icon |
| `user_badges` | id, user_id, badge_id, awarded_at, unique (user_id, badge_id) |
| `reports` | id, quiz_id, reporter_id (nullable), reason, created_at, resolved |

`category` values: General, Science, History, Geography, Sports, Entertainment, Tech, Math, Other.

Live answers stay in memory and are written in one batch at `game_over`.
