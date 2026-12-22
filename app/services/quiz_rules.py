"""Quiz validation for the editor and the API (docs/CONTRACT.md section 8). Pure: no Flask."""

import copy
import re

# Category ids; display names are the i18n keys category.<id>.
CATEGORIES = [
    "general",
    "science",
    "history",
    "geography",
    "sports",
    "tech",
    "math",
    "video_games",
    "tv_movies",
    "music",
    "pop_culture",
    "books",
    "art",
    "food_drink",
    "nature",
    "current_events",
    "everyday_life",
    "language",
    "other",
]
TIME_LIMITS = [5, 10, 15, 20, 30, 45, 60, 90, 120]
POINTS = [500, 1000, 2000]
QUESTION_TYPES = ("mc", "poll")  # one right answer, or no right answer
LIMITS = {
    "title": [3, 80],
    "description": [0, 300],
    "question": [1, 200],
    "option": [1, 80],
    "options": [2, 4],
    "questions": [1, 50],
}


def editor_config():
    return copy.deepcopy(
        {"categories": CATEGORIES, "time_limits": TIME_LIMITS, "points": POINTS, "limits": LIMITS}
    )


def _is_int(value):
    return type(value) is int  # bool is an int subclass, but not a valid number here


def _within(value, limit):
    low, high = LIMITS[limit]
    return low <= len(value) <= high


def validate_quiz(data, existing_ids=()):
    """Check editor input. Returns (clean, errors): clean is the trimmed quiz with each
    question's `id` (None for new ones), or None if there are errors. Errors are
    {"path", "code"} dicts, all of them, in field order."""
    errors = []

    def err(path, code):
        errors.append({"path": path, "code": code})

    def text(path, value, limit, code):
        """Trimmed string, or None (with an error) if it is not a string. PostgreSQL refuses
        NUL, and half an emoji (a lone surrogate) cannot be encoded at all."""
        if not isinstance(value, str) or re.search(r"[\x00\ud800-\udfff]", value):
            err(path, "invalid")
            return None
        value = value.strip()
        if not _within(value, limit):
            err(path, code)
        return value

    if not isinstance(data, dict):
        err("", "invalid")
        return None, errors

    clean = {
        "title": text("title", data.get("title"), "title", "title_length"),
        "description": text(
            "description", data.get("description", ""), "description", "description_length"
        ),
        "category": data.get("category"),
        "questions": [],
    }
    if clean["category"] not in CATEGORIES:
        err("category", "category_invalid")

    questions = data.get("questions")
    if not isinstance(questions, list):
        err("questions", "invalid")
        return None, errors
    if not _within(questions, "questions"):
        err("questions", "questions_count")
        return None, errors

    seen_ids = set()
    for n, q in enumerate(questions):
        path = f"questions.{n}"
        if not isinstance(q, dict):
            err(path, "invalid")
            continue

        qid = q.get("id")
        if qid is not None:
            if not _is_int(qid) or qid not in existing_ids or qid in seen_ids:
                err(f"{path}.id", "invalid")
            else:
                seen_ids.add(qid)

        qtype = q.get("type", "mc")
        if qtype not in QUESTION_TYPES:
            err(f"{path}.type", "type_invalid")
        poll = qtype == "poll"

        qtext = text(f"{path}.text", q.get("text"), "question", "question_length")
        options = q.get("options")
        clean_options = []
        if not isinstance(options, list):
            err(f"{path}.options", "invalid")
            options = []
        elif not _within(options, "options"):
            err(f"{path}.options", "options_count")
        seen = set()
        for m, option in enumerate(options):
            option = text(f"{path}.options.{m}", option, "option", "option_length")
            if option and option.casefold() in seen:
                err(f"{path}.options.{m}", "option_duplicate")
            if option:
                seen.add(option.casefold())
            clean_options.append(option)

        correct, points = q.get("correct"), q.get("points")
        if poll:
            correct, points = None, 0  # whatever was sent is ignored
        elif not isinstance(correct, list):
            err(f"{path}.correct", "invalid")
        elif len(correct) != 1 or not _is_int(correct[0]) or not 0 <= correct[0] < len(options):
            err(f"{path}.correct", "correct_invalid")

        time_limit = q.get("time_limit")
        if not _is_int(time_limit) or time_limit not in TIME_LIMITS:
            err(f"{path}.time_limit", "time_limit_invalid")
        if not poll and (not _is_int(points) or points not in POINTS):
            err(f"{path}.points", "points_invalid")

        clean["questions"].append(
            {
                "id": qid,
                "type": qtype,
                "text": qtext,
                "options": clean_options,
                "correct": correct,
                "time_limit": time_limit,
                "points": points,
            }
        )

    return (None, errors) if errors else (clean, [])
