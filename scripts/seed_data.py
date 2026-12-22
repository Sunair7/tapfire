"""Create the demo user, five sample quizzes, eight demo players and ten games this month
hosted by demo. Safe to run again: it only adds what is missing.

    flask db upgrade
    python scripts/seed_data.py

The games go through the real save path, so the players' XP, levels, badges and daily streaks
come from the same rules as live games. They are skipped if the demo players already exist.

Every demo account's password comes from SEED_PASSWORD. If that is unset, a random one is
generated and printed once, when the first account is created.
"""

import functools
import os
import random
import secrets
import sys
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, or_, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import create_app, db  # noqa: E402
from app.data.demo_quiz import DEMO_QUIZ  # noqa: E402
from app.models import Quiz, User, utcnow  # noqa: E402
from app.services.history import save_game  # noqa: E402
from app.services.progression import is_poll  # noqa: E402
from app.services.quiz_rules import validate_quiz  # noqa: E402
from app.services.scoring import points_for  # noqa: E402

PLAYERS = ("ava", "ben", "cleo", "dmitri", "esme", "finn", "gia", "hugo")
# Days before today of each demo game, oldest first: recent days in a row build daily streaks.
GAME_DAYS = (6, 5, 4, 3, 2, 2, 1, 1, 0, 0)


def mc(text, options, correct, time_limit=20, points=1000):
    return {
        "text": text,
        "options": options,
        "correct": [correct],
        "time_limit": time_limit,
        "points": points,
    }


def poll(text, options, time_limit=20):
    return {"type": "poll", "text": text, "options": options, "time_limit": time_limit}


QUIZZES = [
    {
        "title": DEMO_QUIZ["title"],
        "description": "Quick questions about the web and the tech behind it.",
        "category": "tech",
        "questions": DEMO_QUIZ["questions"],
    },
    {
        "title": "World Geography",
        "description": "Capitals, oceans and mountains around the globe.",
        "category": "geography",
        "questions": [
            mc(
                "What is the capital of Australia?", ["Sydney", "Melbourne", "Canberra", "Perth"], 2
            ),
            mc(
                "Which is the largest ocean on Earth?",
                ["Atlantic", "Indian", "Pacific", "Arctic"],
                2,
            ),
            mc(
                "Which is the largest country by area?",
                ["Russia", "Canada", "China", "United States"],
                0,
            ),
            mc(
                "In which country is Mount Kilimanjaro?",
                ["Kenya", "Tanzania", "Uganda", "Ethiopia"],
                1,
                time_limit=15,
            ),
            mc(
                "True or false: The equator passes through Brazil.",
                ["True", "False"],
                0,
                time_limit=10,
            ),
            mc(
                "What is the capital of Canada?",
                ["Toronto", "Ottawa", "Vancouver", "Montreal"],
                1,
                points=2000,
            ),
        ],
    },
    {
        "title": "Science Basics",
        "description": "Planets, elements and the human body.",
        "category": "science",
        "questions": [
            mc("What is the chemical symbol for gold?", ["Au", "Ag", "Gd", "Go"], 0, time_limit=15),
            mc(
                "Which planet is known as the Red Planet?",
                ["Venus", "Mars", "Jupiter", "Mercury"],
                1,
            ),
            mc(
                "Which gas do plants take in from the air for photosynthesis?",
                ["Oxygen", "Nitrogen", "Carbon dioxide", "Hydrogen"],
                2,
            ),
            mc(
                "True or false: Sound travels faster than light.",
                ["True", "False"],
                1,
                time_limit=10,
            ),
            mc("How many bones are in the adult human body?", ["186", "206", "226", "306"], 1),
            mc(
                "At sea level, at what temperature does water boil?",
                ["90 °C", "100 °C", "110 °C", "120 °C"],
                1,
                points=2000,
            ),
        ],
    },
    {
        "title": "Video Game Classics",
        "description": "Plumbers, hedgehogs and falling blocks.",
        "category": "video_games",
        "questions": [
            mc("What is the name of Mario's brother?", ["Luigi", "Wario", "Toad", "Yoshi"], 0),
            mc(
                "Which company makes the PlayStation consoles?",
                ["Nintendo", "Sony", "Microsoft", "Sega"],
                1,
                time_limit=15,
            ),
            mc(
                "In Minecraft, which green creature sneaks up on players and explodes?",
                ["Zombie", "Skeleton", "Creeper", "Spider"],
                2,
            ),
            mc("What color is Sonic the Hedgehog?", ["Red", "Green", "Blue", "Yellow"], 2, 10),
            mc(
                "In Pac-Man, what does Pac-Man eat to turn the ghosts blue?",
                ["Cherries", "Power pellets", "Keys", "Bells"],
                1,
            ),
            mc(
                "True or false: Tetris was first made in the Soviet Union.",
                ["True", "False"],
                0,
                time_limit=10,
                points=2000,
            ),
        ],
    },
    {
        "title": "Movie Night",
        "description": "Vote on the film and the snack, with some movie trivia in between.",
        "category": "tv_movies",
        "questions": [
            poll("What should we watch tonight?", ["Comedy", "Action", "Horror", "Animation"]),
            mc("Who directed Jaws?", ["George Lucas", "Steven Spielberg", "Ridley Scott"], 1),
            mc(
                "What kind of fish is Nemo in Finding Nemo?",
                ["Clownfish", "Goldfish", "Pufferfish", "Blue tang"],
                0,
                time_limit=15,
            ),
            mc(
                "True or false: Toy Story was Pixar's first feature film.",
                ["True", "False"],
                0,
                time_limit=10,
            ),
            mc(
                "Which film won the first Academy Award for Best Animated Feature?",
                ["Monsters, Inc.", "Shrek", "Spirited Away", "Ice Age"],
                1,
                points=2000,
            ),
            poll("Which snack wins?", ["Popcorn", "Nachos", "Candy"], time_limit=10),
        ],
    },
]


@functools.cache
def seed_password():
    password = os.environ.get("SEED_PASSWORD")
    if not password:
        password = secrets.token_urlsafe(12)
        print(f"Generated password for the demo accounts (shown once): {password}")
    return password


def account(username):
    user = User(username=username, email=f"{username}@example.com")
    user.set_password(seed_password())
    db.session.add(user)
    return user


def play(rng, quiz, players, skill, ended_at):
    """A GameRecord (docs/CONTRACT.md section 9) of `players` playing every question."""
    questions = quiz.to_game_dict()["questions"]
    results = []
    for user in players:
        answers = []
        for i, q in enumerate(questions):
            if rng.random() < 0.08:
                continue  # no answer in time
            limit = q["time_limit"] * 1000
            correct = not is_poll(q) and rng.random() < skill[user.id]
            time_ms = int(limit * rng.uniform(0.08, 0.8))
            wrong = [k for k in range(len(q["options"])) if k not in (q["correct"] or [])]
            answers.append(
                {
                    "q": i,
                    "choice": q["correct"][0] if correct else rng.choice(wrong),
                    "correct": correct,
                    "time_ms": time_ms,
                    "points": points_for(q["points"], time_ms, limit, correct),
                }
            )
        results.append((sum(a["points"] for a in answers), user, answers))
    results.sort(key=lambda r: (-r[0], r[1].username))
    started_at = ended_at - timedelta(minutes=8)
    ranked, rank = [], 0
    for position, (score, user, answers) in enumerate(results, 1):
        if not ranked or score != ranked[-1]["score"]:
            rank = position
        ranked.append(
            {
                "pid": f"p{position}",
                "nickname": user.username,
                "user_id": user.id,
                "claim_hash": None,
                "score": score,
                "rank": rank,
                "correct_count": sum(a["correct"] for a in answers),
                "joined_at": started_at,
                "first_q": 0,
                "answers": answers,
            }
        )
    return {
        "code": f"{rng.randrange(10**6):06d}",
        "quiz_id": quiz.id,
        "host_user_id": quiz.owner_id,
        "title": quiz.title,
        "category": quiz.category,
        "questions": questions,
        "questions_played": len(questions),
        "started_at": started_at,
        "ended_at": ended_at,
        "players": ranked,
    }


def seed_games(demo):
    emails = [f"{name}@example.com" for name in PLAYERS]
    taken = select(User.id).where(
        or_(func.lower(User.username).in_(PLAYERS), User.email.in_(emails))
    )
    if db.session.scalar(taken) is not None:
        print("Demo players already exist: no demo games added.")
        return
    players = [account(name) for name in PLAYERS]
    db.session.commit()
    print(f"Created demo players: {', '.join(PLAYERS)}.")

    rng = random.Random(4)  # the same games on every fresh database
    skill = {user.id: rng.uniform(0.45, 0.95) for user in players}
    quizzes = sorted(demo.quizzes, key=lambda quiz: quiz.id)
    now = utcnow()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    for i, days in enumerate(GAME_DAYS):
        # Oldest first (streaks count in order), and never before this month.
        ended_at = max(
            now - timedelta(days=days, minutes=20 * (len(GAME_DAYS) - i)),
            month_start + timedelta(minutes=i + 1),
        )
        group = rng.sample(players, rng.randint(4, len(players)))
        save_game(play(rng, quizzes[i % len(quizzes)], group, skill, ended_at))
    print(f"Saved {len(GAME_DAYS)} demo games hosted by {demo.username}.")
    for user in sorted(players, key=lambda u: -u.xp):
        print(
            f"  {user.username}: {user.xp} XP, level {user.level}, streak {user.daily_streak},"
            f" {len(user.badges)} badges"
        )


def main():
    app = create_app()
    with app.app_context():
        # Usernames are unique ignoring case, emails are unique: match either, or the insert fails.
        user = db.session.scalar(
            select(User).where(
                or_(func.lower(User.username) == "demo", User.email == "demo@example.com")
            )
        )
        if user is None:
            user = account("demo")
            print("Created user demo.")

        titles = {quiz.title for quiz in user.quizzes}
        for data in QUIZZES:
            clean, errors = validate_quiz(data)
            if errors:
                sys.exit(f"Seed quiz {data['title']!r} is invalid: {errors}")
            if clean["title"] in titles:
                continue
            quiz = Quiz(owner=user)
            db.session.add(quiz)
            quiz.apply(clean)
            print(f"Created quiz {quiz.title!r} ({quiz.question_count} questions).")
        db.session.commit()
        seed_games(user)
        print("Seed data is up to date.")


if __name__ == "__main__":
    main()
