"""Create the demo user and four sample quizzes. Safe to run again: it only adds what is missing.

    flask db upgrade
    python scripts/seed_data.py

The demo user's password comes from SEED_PASSWORD. If that is unset, a random one is
generated and printed once, when the user is created.
"""

import os
import secrets
import sys
from pathlib import Path

from sqlalchemy import func, or_, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import create_app, db  # noqa: E402
from app.data.demo_quiz import DEMO_QUIZ  # noqa: E402
from app.models import Quiz, User  # noqa: E402
from app.services.quiz_rules import validate_quiz  # noqa: E402


def mc(text, options, correct, time_limit=20, points=1000):
    return {
        "text": text,
        "options": options,
        "correct": [correct],
        "time_limit": time_limit,
        "points": points,
    }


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
]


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
            password = os.environ.get("SEED_PASSWORD")
            if not password:
                password = secrets.token_urlsafe(12)
                print(f"Generated password for demo (shown once): {password}")
            user = User(username="demo", email="demo@example.com")
            user.set_password(password)
            db.session.add(user)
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
        print("Seed data is up to date.")


if __name__ == "__main__":
    main()
