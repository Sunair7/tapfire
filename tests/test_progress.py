"""XP, levels, badges and daily streaks applied when a game is saved, and claiming an
anonymous player's XP (docs/CONTRACT.md section 10). The rules themselves are in
test_progression.py; pages and the /claim route are in test_profiles.py."""

import hashlib
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_history import T0, answer, player, record

from app import db
from app.models import Badge, GameSession, Participant, User, UserBadge, utcnow
from app.services.history import claim, pending_claim_xp, save_game
from app.services.progression import level_info

DAY0 = T0.date()  # 2026-12-15


def sha(token):
    return hashlib.sha256(token.encode()).hexdigest()


def right(q, points=1000, ms=1000):
    return answer(q, 0, ms, points)


def wrong(q, ms=3000):
    return answer(q, 1, ms)


def anon(nickname, rank, *answers, token=None, **kw):
    """An anonymous record player; its claim token is "tok-<nickname>" unless given."""
    p = player(nickname, rank, *answers, **kw)
    p["claim_hash"] = sha(token or f"tok-{nickname}")
    return p


def solo(user_id, *answers, nickname="Ana", **over):
    """A one-player game (no placement XP) for this account."""
    host = over.pop("host_id")
    return record(host, [player(nickname, 1, *answers, user_id=user_id)], **over)


def save(flask_app, rec):
    """(game id, progress payloads) of the saved record."""
    with flask_app.app_context():
        game = save_game(rec)
        return game.id, game.progress


def account(flask_app, user_id):
    with flask_app.app_context():
        u = db.session.get(User, user_id)
        return u.xp, u.level, u.daily_streak, u.last_played_on


def set_account(flask_app, user_id, **fields):
    with flask_app.app_context():
        u = db.session.get(User, user_id)
        for k, v in fields.items():
            setattr(u, k, v)
        db.session.commit()


def badges_of(flask_app, user_id):
    with flask_app.app_context():
        return db.session.scalars(
            select(Badge.code)
            .join(UserBadge, UserBadge.badge_id == Badge.id)
            .where(UserBadge.user_id == user_id)
            .order_by(Badge.position)
        ).all()


def participants(flask_app, game_id):
    with flask_app.app_context():
        game = db.session.get(GameSession, game_id)
        return [(p.nickname, p.user_id, p.xp_earned, p.claim_hash) for p in game.participants]


def linked(xp, before, after, badges=(), streak=1):
    return {
        "xp_earned": xp,
        "reason": None,
        "claimable": False,
        "before": level_info(before),
        "after": level_info(after),
        "badges": list(badges),
        "streak": streak,
    }


def unlinked(xp, reason, claimable=False):
    return {
        "xp_earned": xp,
        "reason": reason,
        "claimable": claimable,
        "before": None,
        "after": None,
        "badges": [],
        "streak": None,
    }


@pytest.fixture
def host_id(make_user):
    return make_user("hana")


@pytest.fixture
def ana(make_user, host_id):
    return make_user("ana")


@pytest.fixture
def bob(make_user, host_id):
    return make_user("bob")


# ---- save_game ---------------------------------------------------------------------------


def test_save_game_gives_every_player_xp_and_a_payload(flask_app, host_id, ana, bob):
    five = [right(q) for q in range(5)]
    rec = record(
        host_id,
        [
            # 5 x 20 + streak 3 x 5 + taking part 10 + 1st place 30
            player("Ana", 1, *five, user_id=ana),
            # 10 (half points: no speed bonus) + 20 + 10 + 2nd place 20
            player("Bob", 2, right(0, 500), wrong(1), right(2), user_id=bob),
            anon("Cyd", 3, right(0, 750)),  # 10 + 5 speed + 10 + 3rd place 10
            player("Hana", 4, right(0, 500), user_id=host_id),  # the host: nothing
            anon("Dee", 5),  # no answers, no score: 0 XP, nothing to claim
        ],
        n_questions=5,
        category="science",
    )
    gid, payloads = save(flask_app, rec)

    assert payloads == [
        linked(155, 0, 155, ["first_win", "streak_5", "speed_demon", "perfect_game"]),
        linked(60, 0, 60),
        unlinked(35, "anonymous", claimable=True),
        unlinked(0, "own_game"),
        unlinked(0, "anonymous", claimable=False),
    ]
    assert payloads[0]["after"] == {
        "xp": 155,
        "level": 2,
        "title": "rookie",
        "into": 55,
        "needed": 200,
    }
    assert participants(flask_app, gid) == [
        ("Ana", ana, 155, None),
        ("Bob", bob, 60, None),
        ("Cyd", None, 35, sha("tok-Cyd")),
        ("Hana", host_id, 0, None),
        ("Dee", None, 0, None),
    ]
    assert account(flask_app, ana) == (155, 2, 1, DAY0)
    assert account(flask_app, bob) == (60, 1, 1, DAY0)
    assert account(flask_app, host_id) == (0, 1, 0, None)
    assert badges_of(flask_app, ana) == ["first_win", "streak_5", "speed_demon", "perfect_game"]
    assert badges_of(flask_app, bob) == badges_of(flask_app, host_id) == []
    with flask_app.app_context():
        assert db.session.get(GameSession, gid).category == "science"
        rows = db.session.scalars(select(UserBadge).filter_by(user_id=ana)).all()
        assert {(b.game_session_id, b.awarded_at) for b in rows} == {(gid, T0)}


def test_badges_are_stored_once(flask_app, host_id, ana, bob):
    five = [right(q) for q in range(5)]
    crowd = [player("Ana", 1, *five, user_id=ana), player("Bob", 2, right(0), user_id=bob)]
    save(flask_app, record(host_id, crowd, n_questions=5))
    _, [again, _bob] = save(flask_app, record(host_id, crowd, n_questions=5))
    assert again["badges"] == []  # all four earned again, none new
    assert again["before"]["xp"] == 125 and again["after"]["xp"] == 250  # 2 players: no placement
    assert badges_of(flask_app, ana) == ["first_win", "streak_5", "speed_demon", "perfect_game"]
    with flask_app.app_context():
        assert db.session.scalar(select(db.func.count(UserBadge.id))) == 4


def test_level_up_across_several_levels(flask_app, host_id, ana):
    set_account(flask_app, ana, xp=99, level=1)
    ten = [right(q) for q in range(10)]  # 10 x 20 + 8 x 5 streak + 10, no placement alone
    _, [p] = save(flask_app, solo(ana, *ten, host_id=host_id, n_questions=10))
    assert p["xp_earned"] == 250
    assert p["before"] == {"xp": 99, "level": 1, "title": "rookie", "into": 99, "needed": 100}
    assert p["after"] == {"xp": 349, "level": 3, "title": "apprentice", "into": 49, "needed": 300}
    assert account(flask_app, ana)[:2] == (349, 3)


def test_games_10_on_the_tenth_counted_game(flask_app, host_id, bob):
    for _ in range(9):
        _, [p] = save(flask_app, solo(bob, wrong(0), nickname="Bob", host_id=host_id))
        assert p["badges"] == []
    # Bob hosts and plays his own game: not counted, nothing earned.
    _, [own] = save(flask_app, solo(bob, right(0), nickname="Bob", host_id=bob))
    assert own == unlinked(0, "own_game")
    assert badges_of(flask_app, bob) == []
    _, [p] = save(flask_app, solo(bob, wrong(0), nickname="Bob", host_id=host_id))
    assert p["badges"] == ["games_10"]
    assert badges_of(flask_app, bob) == ["games_10"]
    _, [p] = save(flask_app, solo(bob, wrong(0), nickname="Bob", host_id=host_id))
    assert p["badges"] == []


def test_new_badges_come_in_badges_order(flask_app, host_id, ana, bob):
    for _ in range(9):
        save(flask_app, solo(ana, wrong(0), host_id=host_id))
    five = [right(q) for q in range(5)]
    crowd = [player("Ana", 1, *five, user_id=ana), player("Bob", 2, user_id=bob)]
    _, [p, _] = save(flask_app, record(host_id, crowd, n_questions=5))
    assert p["badges"] == ["first_win", "streak_5", "speed_demon", "perfect_game", "games_10"]


def test_account_deleted_mid_game_is_saved_anonymous_and_not_claimable(flask_app, host_id, ana):
    gone = ana + 1000  # no such user
    rec = record(host_id, [player("Ana", 1, right(0), user_id=ana), player("Zed", 2, user_id=gone)])
    rec["players"][1]["claim_hash"] = None  # linked players never carry one
    gid, [_, p] = save(flask_app, rec)
    assert p == unlinked(0, "anonymous")
    assert participants(flask_app, gid)[1] == ("Zed", None, 0, None)

    rec = record(host_id, [player("Zed", 1, right(0), user_id=gone)])
    gid, [p] = save(flask_app, rec)
    assert p == unlinked(30, "anonymous", claimable=False)  # earned, but nobody can claim it
    assert participants(flask_app, gid) == [("Zed", None, 30, None)]


def test_category_is_optional(flask_app, host_id):
    gid, _ = save(flask_app, record(host_id, []))  # Phase 3 records have no category
    with flask_app.app_context():
        assert db.session.get(GameSession, gid).category is None


def test_failed_save_leaves_accounts_untouched(flask_app, host_id, ana):
    rec = record(host_id, [player("Ana", 1, right(0), user_id=ana), anon("Bob", 2, right(1, 500))])
    rec["players"][1]["answers"][0]["time_ms"] = None  # NOT NULL: fails after progress is applied
    with flask_app.app_context():
        with pytest.raises(Exception):  # noqa: B017  (any database error)
            save_game(rec)
        db.session.rollback()
    assert account(flask_app, ana) == (0, 1, 0, None)
    assert badges_of(flask_app, ana) == []
    with flask_app.app_context():
        assert db.session.scalar(select(db.func.count(GameSession.id))) == 0
    # The next save still works and counts from 0.
    _, [p] = save(flask_app, record(host_id, [player("Ana", 1, right(0), user_id=ana)]))
    assert p["before"]["xp"] == 0 and account(flask_app, ana)[0] == 30


# ---- daily streak --------------------------------------------------------------------------


def test_daily_streak_counts_utc_days(flask_app, host_id, ana):
    def play(ended_at):
        _, [p] = save(flask_app, solo(ana, right(0), host_id=host_id, ended_at=ended_at))
        return p["streak"]

    plus_two = timezone(timedelta(hours=2))
    assert play(datetime(2026, 12, 13, 10, 0, tzinfo=UTC)) == 1
    assert play(datetime(2026, 12, 14, 23, 59, tzinfo=UTC)) == 2
    assert play(datetime(2026, 12, 15, 0, 1, tzinfo=UTC)) == 3
    assert play(datetime(2026, 12, 15, 18, 0, tzinfo=UTC)) == 3  # same day: unchanged
    # 01:00 on the 17th at UTC+2 is still the 16th in UTC: the next day, not a gap.
    assert play(datetime(2026, 12, 17, 1, 0, tzinfo=plus_two)) == 4
    assert account(flask_app, ana)[2:] == (4, date(2026, 12, 16))
    assert play(datetime(2026, 12, 18, 9, 0, tzinfo=UTC)) == 1  # the 17th was missed
    assert account(flask_app, ana)[2:] == (1, date(2026, 12, 18))


# ---- claim -----------------------------------------------------------------------------------


def recent_game(flask_app, host_id, *players, hours_ago=1, **over):
    """Save a game that ended `hours_ago` hours ago; returns its id."""
    ended = utcnow() - timedelta(hours=hours_ago)
    start = ended - timedelta(minutes=5)
    return save(flask_app, record(host_id, players, ended_at=ended, started_at=start, **over))[0]


def claim_as(flask_app, user_id, token):
    with flask_app.app_context():
        return claim(db.session.get(User, user_id), token)


def pending(flask_app, token):
    with flask_app.app_context():
        return pending_claim_xp(token)


def test_claim_links_the_player_and_adds_progress(flask_app, host_id, ana, bob):
    five = [right(q) for q in range(5)]
    gid = recent_game(
        flask_app,
        host_id,
        anon("Cyd", 1, *five),  # 155 XP and four badges
        player("Bob", 2, right(0), user_id=bob),
        anon("Dee", 3),
        n_questions=5,
    )
    assert pending(flask_app, "tok-Cyd") == 155
    set_account(flask_app, ana, xp=50)
    p = claim_as(flask_app, ana, "tok-Cyd")
    assert p == linked(155, 50, 205, ["first_win", "streak_5", "speed_demon", "perfect_game"])
    assert account(flask_app, ana)[:3] == (205, 2, 1)
    assert badges_of(flask_app, ana) == ["first_win", "streak_5", "speed_demon", "perfect_game"]
    assert participants(flask_app, gid)[0] == ("Cyd", ana, 155, None)
    # Used up: neither the same user nor anyone else can claim it again.
    assert pending(flask_app, "tok-Cyd") is None
    assert claim_as(flask_app, ana, "tok-Cyd") is None
    assert claim_as(flask_app, bob, "tok-Cyd") is None
    assert account(flask_app, ana)[0] == 205


def test_claim_counts_the_game_for_games_10(flask_app, host_id, ana):
    for _ in range(9):
        save(flask_app, solo(ana, wrong(0), host_id=host_id))
    recent_game(flask_app, host_id, anon("Cyd", 1, wrong(0)))
    assert claim_as(flask_app, ana, "tok-Cyd")["badges"] == ["games_10"]


def test_claim_streak_uses_the_games_day(flask_app, host_id, ana):
    gid = recent_game(flask_app, host_id, anon("Cyd", 1, right(0)))
    with flask_app.app_context():
        game_day = db.session.get(GameSession, gid).ended_at.date()
    # Ana has played since (a later UTC day): an old game claimed late changes nothing.
    later = game_day + timedelta(days=1)
    set_account(flask_app, ana, daily_streak=3, last_played_on=later)
    assert claim_as(flask_app, ana, "tok-Cyd")["streak"] == 3
    assert account(flask_app, ana)[2:] == (3, later)


def test_claim_from_a_fresh_account_starts_the_streak(flask_app, host_id, ana):
    recent_game(flask_app, host_id, anon("Cyd", 1, right(0)), hours_ago=0)
    assert claim_as(flask_app, ana, "tok-Cyd")["streak"] == 1
    assert account(flask_app, ana)[2:] == (1, utcnow().date())


def test_claim_window_is_24_hours(flask_app, host_id, ana):
    recent_game(flask_app, host_id, anon("Old", 1, right(0)), hours_ago=25)
    recent_game(flask_app, host_id, anon("New", 1, right(0)), hours_ago=23)
    assert pending(flask_app, "tok-Old") is None
    assert claim_as(flask_app, ana, "tok-Old") is None
    assert pending(flask_app, "tok-New") == 30
    assert claim_as(flask_app, ana, "tok-New")["xp_earned"] == 30


def test_host_cannot_claim_a_player_in_their_own_game(flask_app, host_id):
    recent_game(flask_app, host_id, anon("Cyd", 1, right(0)))
    assert claim_as(flask_app, host_id, "tok-Cyd") is None
    assert account(flask_app, host_id)[0] == 0
    assert pending(flask_app, "tok-Cyd") == 30  # still there for someone else


def test_player_already_in_the_game_cannot_claim_another_seat(flask_app, host_id, ana, bob):
    recent_game(
        flask_app,
        host_id,
        player("Ana", 1, right(0), user_id=ana),
        anon("Ana2", 2, right(1, 500)),
        anon("Cyd", 3, right(1, 500)),
    )
    before = account(flask_app, ana)
    assert claim_as(flask_app, ana, "tok-Ana2") is None
    assert account(flask_app, ana) == before
    # Two anonymous seats, one account: only the first claim counts.
    assert claim_as(flask_app, bob, "tok-Ana2") is not None
    assert claim_as(flask_app, bob, "tok-Cyd") is None


def test_zero_xp_and_linked_players_have_nothing_to_claim(flask_app, host_id, ana, bob):
    recent_game(flask_app, host_id, anon("Dee", 1), player("Bob", 2, user_id=bob))
    assert pending(flask_app, "tok-Dee") is None
    assert claim_as(flask_app, ana, "tok-Dee") is None


@pytest.mark.parametrize(
    "token",
    [None, "", 42, ["tok-Cyd"], "tök-Cyd", "x" * 65, "tok-Cyd\x00", "TOK-CYD"],
)
def test_bad_tokens_claim_nothing(flask_app, host_id, ana, token):
    recent_game(flask_app, host_id, anon("Cyd", 1, right(0)))
    assert pending(flask_app, token) is None
    assert claim_as(flask_app, ana, token) is None


def test_token_length_limit(flask_app, host_id, ana):
    recent_game(
        flask_app,
        host_id,
        anon("Max", 1, right(0), token="m" * 64),
        anon("Big", 2, right(1, 500), token="b" * 65),  # longer than a rejoin token can be
    )
    assert pending(flask_app, "b" * 65) is None
    assert claim_as(flask_app, ana, "m" * 64)["xp_earned"] == 30


def test_joining_without_answering_keeps_no_streak_and_does_not_count(flask_app, host_id, ana):
    _, [idle] = save(
        flask_app, solo(ana, host_id=host_id, ended_at=datetime(2026, 12, 13, tzinfo=UTC))
    )
    assert idle["xp_earned"] == 0 and idle["streak"] == 0
    assert account(flask_app, ana) == (0, 1, 0, None)
    for _ in range(9):
        save(flask_app, solo(ana, wrong(0), host_id=host_id))
    _, [p] = save(flask_app, solo(ana, host_id=host_id))  # an idle 11th join: still 9 counted
    assert p["badges"] == []
    _, [p] = save(flask_app, solo(ana, wrong(0), host_id=host_id))
    assert p["badges"] == ["games_10"]


def test_joining_without_answering_shows_a_lapsed_streak_as_0(flask_app, host_id, ana):
    set_account(flask_app, ana, daily_streak=5, last_played_on=date(2026, 1, 1))
    _, [p] = save(flask_app, solo(ana, host_id=host_id))
    assert (p["xp_earned"], p["streak"]) == (0, 0)


def test_one_seat_per_account_per_game_in_the_database(flask_app, host_id, ana):
    gid, _ = save(flask_app, solo(ana, right(0), host_id=host_id))
    with flask_app.app_context():
        db.session.add(Participant(
            session_id=gid, user_id=ana, nickname="Ana2", score=0, rank=2, correct_count=0,
            first_question=0, xp_earned=0, joined_at=utcnow(),
        ))  # fmt: skip
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
        for n in range(2):  # anonymous seats are not limited
            db.session.add(Participant(
                session_id=gid, user_id=None, nickname=f"Anon{n}", score=0, rank=2,
                correct_count=0, first_question=0, xp_earned=0, joined_at=utcnow(),
            ))  # fmt: skip
        db.session.commit()
