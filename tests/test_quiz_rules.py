"""validate_quiz and editor_config against docs/CONTRACT.md section 8."""

import copy

import pytest

from app.services.quiz_rules import CATEGORIES, POINTS, TIME_LIMITS, editor_config, validate_quiz


def question(**over):
    q = {
        "text": "Closest star?",
        "options": ["Sun", "Sirius"],
        "correct": [0],
        "time_limit": 20,
        "points": 1000,
    }
    q.update(over)
    return q


def quiz(**over):
    data = {"title": "Space Trivia", "description": "", "category": "science"}
    data["questions"] = [question()]
    data.update(over)
    return data


def errors_of(data, existing_ids=()):
    clean, errors = validate_quiz(data, existing_ids)
    assert (clean is None) == bool(errors)
    return [(e["path"], e["code"]) for e in errors]


def q_errors(existing_ids=(), **over):
    return errors_of(quiz(questions=[question(**over)]), existing_ids)


def test_editor_config_matches_contract():
    assert editor_config() == {
        "categories": [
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
        ],  # fmt: skip
        "time_limits": [5, 10, 15, 20, 30, 45, 60, 90, 120],
        "points": [500, 1000, 2000],
        "limits": {
            "title": [3, 80],
            "description": [0, 300],
            "question": [1, 200],
            "option": [1, 80],
            "options": [2, 4],
            "questions": [1, 50],
        },
    }


def test_editor_config_is_a_copy():
    editor_config()["limits"]["title"][1] = 999
    editor_config()["categories"].clear()
    assert (
        editor_config()["limits"]["title"] == [3, 80] and len(editor_config()["categories"]) == 19
    )


def test_valid_quiz_returns_clean_data():
    data = quiz(
        title="  Space Trivia  ",
        description="  Stars ",
        questions=[
            question(text=" Closest star? ", options=[" Sun", "Sirius "], correct=[1]),
            question(id=7, time_limit=5, points=2000),
        ],
        is_public=True,
        owner_id=99,
    )
    before = copy.deepcopy(data)
    clean, errors = validate_quiz(data, existing_ids={7})
    assert errors == []
    assert clean == {
        "title": "Space Trivia",
        "description": "Stars",
        "category": "science",
        "questions": [
            {
                "id": None,
                "type": "mc",
                "text": "Closest star?",
                "options": ["Sun", "Sirius"],
                "correct": [1],
                "time_limit": 20,
                "points": 1000,
            },
            {
                "id": 7,
                "type": "mc",
                "text": "Closest star?",
                "options": ["Sun", "Sirius"],
                "correct": [0],
                "time_limit": 5,
                "points": 2000,
            },
        ],
    }
    assert data == before  # input not modified


@pytest.mark.parametrize(
    "bad", ["Space\x00Trivia", "Space \ud83d Trivia"], ids=["nul", "surrogate"]
)
def test_text_no_database_can_store_is_refused(bad):
    assert errors_of(quiz(title=bad)) == [("title", "invalid")]
    assert errors_of(quiz(questions=[question(options=["a", bad])])) == [
        ("questions.0.options.1", "invalid")
    ]


def test_description_is_optional():
    data = quiz()
    del data["description"]
    clean, errors = validate_quiz(data)
    assert errors == [] and clean["description"] == ""


@pytest.mark.parametrize("data", [None, [], "quiz", 5, True])
def test_body_must_be_an_object(data):
    assert errors_of(data) == [("", "invalid")]


@pytest.mark.parametrize(
    "title, ok",
    [
        ("abc", True),
        ("ab", False),
        ("a" * 80, True),
        ("a" * 81, False),
        ("  ab  ", False),  # trimmed before the length check
        ("  " + "a" * 80 + "  ", True),
        ("", False),
        ("   ", False),
        ("ééé", True),  # characters, not bytes
    ],
)
def test_title_length(title, ok):
    assert errors_of(quiz(title=title)) == ([] if ok else [("title", "title_length")])


@pytest.mark.parametrize("title", [None, 5, ["abc"], {"x": 1}])
def test_title_wrong_type(title):
    assert errors_of(quiz(title=title)) == [("title", "invalid")]


def test_title_missing():
    data = quiz()
    del data["title"]
    assert errors_of(data) == [("title", "invalid")]


@pytest.mark.parametrize(
    "description, expected",
    [
        ("a" * 300, []),
        (" " + "a" * 300 + " ", []),
        ("a" * 301, [("description", "description_length")]),
        (None, [("description", "invalid")]),
        (3, [("description", "invalid")]),
    ],
)
def test_description(description, expected):
    assert errors_of(quiz(description=description)) == expected


@pytest.mark.parametrize("category", CATEGORIES)
def test_every_category_is_accepted(category):
    assert errors_of(quiz(category=category)) == []


@pytest.mark.parametrize("category", ["General", "", " general", "space", None, 1, ["general"]])
def test_category_invalid(category):
    assert errors_of(quiz(category=category)) == [("category", "category_invalid")]


def test_category_missing():
    data = quiz()
    del data["category"]
    assert errors_of(data) == [("category", "category_invalid")]


@pytest.mark.parametrize("questions", [None, {}, "abc", 3])
def test_questions_wrong_type(questions):
    assert errors_of(quiz(questions=questions)) == [("questions", "invalid")]


def test_questions_missing():
    data = quiz()
    del data["questions"]
    assert errors_of(data) == [("questions", "invalid")]


@pytest.mark.parametrize("count, ok", [(0, False), (1, True), (50, True), (51, False)])
def test_questions_count(count, ok):
    data = quiz(questions=[question() for _ in range(count)])
    assert errors_of(data) == ([] if ok else [("questions", "questions_count")])


@pytest.mark.parametrize("item", [None, "q", 1, ["Closest star?"]])
def test_question_must_be_an_object(item):
    assert errors_of(quiz(questions=[question(), item])) == [("questions.1", "invalid")]


@pytest.mark.parametrize(
    "text, ok",
    [("?", True), ("", False), ("   ", False), ("a" * 200, True), ("a" * 201, False),
     ("  " + "a" * 200 + "  ", True)],
)  # fmt: skip
def test_question_length(text, ok):
    assert q_errors(text=text) == ([] if ok else [("questions.0.text", "question_length")])


@pytest.mark.parametrize("text", [None, 5, ["a"]])
def test_question_text_wrong_type(text):
    assert q_errors(text=text) == [("questions.0.text", "invalid")]


@pytest.mark.parametrize("n, ok", [(1, False), (2, True), (3, True), (4, True), (5, False)])
def test_options_count(n, ok):
    options = [f"opt {i}" for i in range(n)]
    assert q_errors(options=options) == ([] if ok else [("questions.0.options", "options_count")])


@pytest.mark.parametrize("options", [None, "Sun,Sirius", {"0": "Sun"}])
def test_options_wrong_type(options):
    # correct [0] is then out of range for zero options
    assert q_errors(options=options) == [
        ("questions.0.options", "invalid"),
        ("questions.0.correct", "correct_invalid"),
    ]


@pytest.mark.parametrize(
    "option, ok",
    [("a", True), ("", False), ("  ", False), ("b" * 80, True), ("b" * 81, False),
     (" " + "b" * 80 + " ", True)],
)  # fmt: skip
def test_option_length(option, ok):
    errors = q_errors(options=["Sun", option])
    assert errors == ([] if ok else [("questions.0.options.1", "option_length")])


@pytest.mark.parametrize("option", [None, 1, ["Sun"]])
def test_option_wrong_type(option):
    assert q_errors(options=["Sun", option]) == [("questions.0.options.1", "invalid")]


@pytest.mark.parametrize(
    "options, path",
    [
        (["Sun", "sun"], "questions.0.options.1"),
        ([" Sun", "SUN  "], "questions.0.options.1"),
        (["Sun", "Moon", "sUn"], "questions.0.options.2"),
        (["Sun", "Moon", "Mars", "moon"], "questions.0.options.3"),
    ],
)
def test_option_duplicate_ignores_case_and_spaces(options, path):
    assert q_errors(options=options) == [(path, "option_duplicate")]


def test_empty_options_are_not_duplicates_of_each_other():
    assert q_errors(options=["Sun", "", ""]) == [
        ("questions.0.options.1", "option_length"),
        ("questions.0.options.2", "option_length"),
    ]


@pytest.mark.parametrize("correct", [[0], [1]])
def test_correct_valid(correct):
    assert q_errors(correct=correct) == []


@pytest.mark.parametrize(
    "correct",
    [[], [2], [-1], [0, 1], [0, 0], [True], [False], [0.0], ["0"], [None], [[0]]],
)
def test_correct_invalid(correct):
    assert q_errors(correct=correct) == [("questions.0.correct", "correct_invalid")]


@pytest.mark.parametrize("correct", [0, None, "0", {"0": 0}])
def test_correct_wrong_type(correct):
    assert q_errors(correct=correct) == [("questions.0.correct", "invalid")]


def test_correct_uses_this_questions_option_count():
    assert q_errors(options=["a", "b", "c", "d"], correct=[3]) == []
    assert q_errors(options=["a", "b", "c"], correct=[3]) == [
        ("questions.0.correct", "correct_invalid")
    ]


@pytest.mark.parametrize("time_limit", TIME_LIMITS)
def test_every_time_limit_is_accepted(time_limit):
    assert q_errors(time_limit=time_limit) == []


@pytest.mark.parametrize("time_limit", [0, 1, 25, 121, -20, 20.0, "20", True, None, [20]])
def test_time_limit_invalid(time_limit):
    assert q_errors(time_limit=time_limit) == [("questions.0.time_limit", "time_limit_invalid")]


@pytest.mark.parametrize("points", POINTS)
def test_every_points_value_is_accepted(points):
    assert q_errors(points=points) == []


@pytest.mark.parametrize("points", [0, 100, 750, 1500, 1000.0, "1000", True, None, [1000]])
def test_points_invalid(points):
    assert q_errors(points=points) == [("questions.0.points", "points_invalid")]


def test_missing_question_fields():
    errors = errors_of(quiz(questions=[{}]))
    assert errors == [
        ("questions.0.text", "invalid"),
        ("questions.0.options", "invalid"),
        ("questions.0.correct", "invalid"),
        ("questions.0.time_limit", "time_limit_invalid"),
        ("questions.0.points", "points_invalid"),
    ]


def test_known_question_id_is_kept():
    clean, errors = validate_quiz(quiz(questions=[question(id=40)]), existing_ids={40, 41})
    assert errors == [] and clean["questions"][0]["id"] == 40


def test_null_id_means_new_question():
    clean, errors = validate_quiz(quiz(questions=[question(id=None)]), existing_ids={40})
    assert errors == [] and clean["questions"][0]["id"] is None


@pytest.mark.parametrize(
    "qid, existing",
    [
        (40, ()),  # new quiz: no ids at all
        (40, {41}),  # another quiz's question
        ("40", {40}),
        (40.0, {40}),
        (True, {1}),  # True == 1 and hashes the same
        ([40], {40}),
        (-1, {40}),
    ],
)
def test_unknown_question_id_is_invalid(qid, existing):
    assert q_errors(existing, id=qid) == [("questions.0.id", "invalid")]


def test_same_question_id_twice_is_invalid():
    data = quiz(questions=[question(id=40), question(id=40)])
    assert errors_of(data, {40}) == [("questions.1.id", "invalid")]


def test_collects_every_error_in_field_order():
    data = {
        "title": "ab",
        "description": "d" * 301,
        "category": "space",
        "questions": [
            question(),
            question(
                id=999,
                text="",
                options=["Yes", "yes", "x" * 81, "No", "Maybe"],
                correct=[],
                time_limit=7,
                points=1,
            ),
            "not a question",
        ],
    }
    assert errors_of(data, existing_ids={1}) == [
        ("title", "title_length"),
        ("description", "description_length"),
        ("category", "category_invalid"),
        ("questions.1.id", "invalid"),
        ("questions.1.text", "question_length"),
        ("questions.1.options", "options_count"),
        ("questions.1.options.1", "option_duplicate"),
        ("questions.1.options.2", "option_length"),
        ("questions.1.correct", "correct_invalid"),
        ("questions.1.time_limit", "time_limit_invalid"),
        ("questions.1.points", "points_invalid"),
        ("questions.2", "invalid"),
    ]


def test_too_many_questions_reports_only_the_count():
    # A 256 KB body of 87k empty questions must not produce one error per question.
    data = quiz(title="", questions=[question(text="")] * 51)
    assert errors_of(data) == [("title", "title_length"), ("questions", "questions_count")]


def test_huge_question_list_gives_a_small_answer():
    _clean, errors = validate_quiz(quiz(questions=[{}] * 80_000))
    assert errors == [{"path": "questions", "code": "questions_count"}]


def test_error_dicts_have_only_path_and_code():
    _clean, errors = validate_quiz(quiz(title=""))
    assert errors == [{"path": "title", "code": "title_length"}]
