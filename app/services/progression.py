"""XP, levels, titles, badges and daily streaks (docs/CONTRACT.md section 10).

Pure: plain values and GameRecord player dicts in, plain values out. These rules
live here and nowhere else.
"""

from datetime import timedelta

BADGES = ("first_win", "streak_5", "speed_demon", "perfect_game", "games_10")
# (from level, title id), highest first
TITLES = (
    (20, "legend"),
    (16, "genius"),
    (12, "mastermind"),
    (8, "expert"),
    (5, "scholar"),
    (3, "apprentice"),
    (1, "rookie"),
)

CORRECT_XP = 10
SPEED_XP = 10  # full points earn all of it, half points (the slowest correct answer) none
STREAK_XP = 5
STREAK_FROM = 3  # the 3rd correct answer in a row is the first to earn the streak bonus
TAKING_PART_XP = 10
PLACEMENT_XP = {1: 30, 2: 20, 3: 10}
PLACEMENT_MIN_PLAYERS = 3
SPEED_DEMON_MS = 2000
DAY = timedelta(days=1)


def is_poll(question):
    return question.get("type") == "poll"


def _runs(player, questions, questions_played):
    """(answer or None, correct answers in a row ending here) for each quiz question the
    player could answer. A wrong or missing answer resets the row to 0; polls are skipped."""
    by_q = {a["q"]: a for a in player["answers"]}
    run = 0
    for q in range(player["first_q"], questions_played):
        if is_poll(questions[q]):
            continue
        a = by_q.get(q)
        run = run + 1 if a and a["correct"] else 0
        yield a, run


def xp_for(player, questions, questions_played, player_count):
    """XP one GameRecord player earns. Independent of the points a host sets."""
    xp = 0
    answered = False
    for a, run in _runs(player, questions, questions_played):
        answered = answered or a is not None
        if run:
            points = questions[a["q"]]["points"]
            speed = SPEED_XP * (2 * a["points"] - points) // points
            xp += CORRECT_XP + min(max(speed, 0), SPEED_XP)
            if run >= STREAK_FROM:
                xp += STREAK_XP
    if answered:  # a poll vote alone is not taking part
        xp += TAKING_PART_XP
    if player_count >= PLACEMENT_MIN_PLAYERS and player["score"] > 0:
        xp += PLACEMENT_XP.get(player["rank"], 0)
    return xp


def xp_to_reach(level):
    return 50 * level * (level - 1)


def level_for(xp):
    level = 1
    while xp_to_reach(level + 1) <= xp:
        level += 1
    return level


def title_for(level):
    return next(title for start, title in TITLES if level >= start)


def level_info(xp):
    """LevelInfo: total XP, level, title id, XP into this level, XP this level needs."""
    level = level_for(xp)
    start = xp_to_reach(level)
    return {
        "xp": xp,
        "level": level,
        "title": title_for(level),
        "into": xp - start,
        "needed": xp_to_reach(level + 1) - start,
    }


def game_badges(player, questions, questions_played, player_count):
    """Badge codes one game earns on its own, in BADGES order. Quiz questions only."""
    runs = list(_runs(player, questions, questions_played))
    best_run = max((run for _, run in runs), default=0)
    fast = sum(1 for a, run in runs if run and a["time_ms"] < SPEED_DEMON_MS)
    earned = set()
    if player["rank"] == 1 and player_count >= 2 and player["score"] > 0:
        earned.add("first_win")
    if best_run >= 5:
        earned.add("streak_5")
    if fast >= 3:
        earned.add("speed_demon")
    if len(runs) >= 5 and player["first_q"] == 0 and best_run == len(runs):
        earned.add("perfect_game")
    return [code for code in BADGES if code in earned]


def games_badges(games_played):
    """Count-based badge codes for a user with this many counted games."""
    return ["games_10"] if games_played >= 10 else []


def next_streak(streak, last_played_on, day):
    """(daily streak, last_played_on) after playing on `day` (UTC date)."""
    if last_played_on is None or day > last_played_on + DAY:
        return 1, day
    if day == last_played_on + DAY:
        return streak + 1, day
    return streak, last_played_on  # same day, or an older game claimed late


def current_streak(streak, last_played_on, today):
    """The streak to show: it lapses once a whole day passes without a game."""
    return streak if last_played_on is not None and last_played_on >= today - DAY else 0
