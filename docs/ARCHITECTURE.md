# Architecture

## Components

```mermaid
flowchart LR
    subgraph Browser
        H["Host screen<br/>host/game.html + host.js"]
        P["Player phone<br/>player/play.html + player.js"]
    end
    subgraph Server["Flask process (one worker, threading mode)"]
        R["routes/game.py<br/>pages, QR code"]
        W["auth.py, routes/quiz.py,<br/>history.py, profile.py<br/>accounts, editor, reports, XP pages"]
        S["sockets.py<br/>events, timer"]
        G["services/game_state.py<br/>live games in memory"]
        SC["services/scoring.py"]
        M["services/moderation.py<br/>nickname rules, profanity"]
        RL["services/rate_limit.py"]
        HS["services/history.py<br/>save games, reports, XP awards"]
        PG["services/progression.py<br/>XP, levels, badges, streaks (pure)"]
        DB[("SQLite / PostgreSQL<br/>models.py")]
    end
    H -- "HTTP: POST /host, GET /host/code" --> R
    P -- "HTTP: GET /play" --> R
    H <-- "Socket.IO" --> S
    P <-- "Socket.IO" --> S
    S --> G
    S --> RL
    S -- "at game over" --> HS
    G --> SC
    G --> M
    R --> G
    W --> HS
    HS --> PG
    HS --> DB
    W --> DB
```

- **The server owns the game.** Timer, deadlines, scoring and correct answers live only in `game_state.py`. The correct answer leaves the server only inside `results`.
- **`game_state.py` has no Flask or Socket.IO imports.** Callers pass the time in; `sockets.py` does all broadcasting. Moving live state to Redis later touches only this module.
- **One process.** Live state is in memory, so the app must run as a single worker. More workers need Redis as a Socket.IO message queue and shared game state.
- **Live games never touch the database** until they end. Then one batch write saves the game, its players and answers, and every account's XP, level, streak and badges in a single transaction.
- **`progression.py` is pure.** XP, level, badge and streak rules are plain functions with no Flask or database imports, so they are tested on their own and used by both saving and claiming.

## Event flow

```mermaid
sequenceDiagram
    participant H as Host
    participant S as Server
    participant P as Player
    H->>S: POST /host (CSRF)
    S-->>H: redirect /host/123456 (host token in session)
    H->>S: host_join {code}
    S-->>H: ack {state: lobby}
    P->>S: join {code, nickname}
    S-->>P: ack {player_id, token, state}
    S-->>H: lobby_update
    H->>S: start
    S-->>P: question {q, text, options, remaining_ms}
    S-->>H: question
    Note over S: timer = deadline + 500 ms grace
    P->>S: answer {q, choice}
    S-->>P: ack {ok} (no correctness)
    S-->>H: answer_count (and poll_votes on a poll: live bars, host only)
    Note over S: closes at the deadline,<br/>when everyone answered, or on reveal
    S-->>P: results {correct, counts, standings}
    S-->>H: results
    H->>S: next
    S-->>P: question ... (repeat)
    H->>S: next (after the last question)
    S-->>P: game_over {standings}
    S-->>H: game_over
    Note over S: host logged in: save game + XP (one transaction)
    S-->>H: game_saved {report_url}
    S-->>P: progress {xp_earned, before, after, badges, streak}
```

## Saving a game and awarding XP

A game is saved only if its host was logged in. At game over `sockets.py` asks `game_state` for a GameRecord (players, ranks, every answer and a copy of the quiz) and hands it to `history.save_game`, which writes everything in one transaction and works out each player's `progress`:

- **Logged-in players** get XP, maybe a new level, new badges and an updated daily streak on their account. A host never earns XP in their own game.
- **Anonymous players** get their XP saved on their participant row with a hash of their rejoin token. Signing up or logging in within 24 hours (`POST /claim`) moves those XP onto the new account.

The `progress` payload is kept with the live game, so a phone that reconnects after the final screen still sees its XP.

## Reconnection

A player's `join` ack carries a secret `token`, kept in `localStorage`. After a dropped connection (a phone screen locking, say) the page sends `rejoin {code, token}` and gets its full state back, including the open question if it hasn't answered yet. The host page sends `host_join` again on every reconnect; its session cookie proves it is the host.
