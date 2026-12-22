"""Public profiles, the monthly leaderboard, the site header and POST /claim
(docs/CONTRACT.md section 10)."""

import re
from datetime import UTC, datetime, timedelta, timezone

import pytest
from conftest import flashes, log_in
from markupsafe import escape
from sqlalchemy import select
from test_history import T0, player, record
from test_progress import account, anon, recent_game, right, save, set_account, wrong

import config
from app import create_app, db, limiter, socketio
from app.i18n import t
from app.models import GameSession, Participant, User, UserBadge, utcnow
from app.services.history import monthly_leaderboard, monthly_rank, profile_stats
from app.services.progression import BADGES

pytestmark = pytest.mark.usefixtures("clean_db")


@pytest.fixture
def host_id(make_user):
    return make_user("hana")


@pytest.fixture
def ana(make_user, host_id):
    return make_user("Ana", email="ana.private@mail.test")


def client_for(flask_app, user_id=None):
    c = flask_app.test_client()
    return log_in(c, user_id) if user_id else c


def page(http, path):
    resp = http.get(path)
    assert resp.status_code == 200, resp.status_code
    return resp.get_data(as_text=True)


# ---- POST /claim ---------------------------------------------------------------------------


@pytest.fixture
def cyd_game(flask_app, host_id):
    """A game that ended an hour ago. Anonymous Cyd ("tok-Cyd") won 155 XP and four badges."""
    five = [right(q) for q in range(5)]
    return recent_game(
        flask_app, host_id, anon("Cyd", 1, *five), anon("P2", 2), anon("P3", 3), n_questions=5
    )


def test_claim_logged_in(flask_app, ana, cyd_game):
    http = client_for(flask_app, ana)
    resp = http.post("/claim", data={"token": "tok-Cyd"})
    assert (resp.status_code, resp.headers["Location"]) == (302, "/profile#claimed")
    assert flashes(http) == [("success", t("flash.claimed", xp=155))]
    assert account(flask_app, ana)[:3] == (155, 2, 1)
    assert http.get("/profile").headers["Location"] == "/u/Ana"


def test_claim_logged_out_then_sign_up(flask_app, http, cyd_game):
    resp = http.post("/claim", data={"token": "tok-Cyd"})
    assert (resp.status_code, resp.headers["Location"]) == (302, "/signup#claimed")
    with http.session_transaction() as s:
        assert s["claim"] == "tok-Cyd"
        assert "_flashes" not in s
    assert str(escape(t("auth.claim_pending", xp="155"))) in page(http, "/signup")
    assert str(escape(t("auth.claim_pending_login", xp="155"))) in page(http, "/login")

    form = {"username": "Neo", "email": "neo@example.com", "password": "correct horse"}
    assert http.post("/signup", data=form).status_code == 302
    assert flashes(http) == [
        ("success", t("flash.signed_up", username="Neo")),
        ("success", t("flash.claimed", xp=155)),
    ]
    with http.session_transaction() as s:
        assert "claim" not in s
    with flask_app.app_context():
        neo = db.session.scalars(select(User).filter_by(username="Neo")).one()
        assert (neo.xp, neo.level, neo.daily_streak) == (155, 2, 1)
        assert len(neo.badges) == 4


def test_claim_logged_out_then_log_in(flask_app, http, ana, cyd_game):
    http.post("/claim", data={"token": "tok-Cyd"})
    resp = http.post("/login", data={"login": "ana", "password": "password-Ana"})
    assert resp.status_code == 302
    assert flashes(http) == [
        ("success", t("flash.logged_in", username="Ana")),
        ("success", t("flash.claimed", xp=155)),
    ]
    assert account(flask_app, ana)[0] == 155


def test_failed_login_keeps_the_pending_claim(flask_app, http, ana, cyd_game):
    http.post("/claim", data={"token": "tok-Cyd"})
    assert http.post("/login", data={"login": "ana", "password": "wrong"}).status_code == 200
    with http.session_transaction() as s:
        assert s["claim"] == "tok-Cyd"


def test_claim_logged_out_with_a_bad_token(flask_app, http, cyd_game, rendered):
    resp = http.post("/claim", data={"token": "nope"})
    assert resp.headers["Location"] == "/signup#claimed"
    assert flashes(http) == [("error", t("flash.claim_failed"))]
    with http.session_transaction() as s:
        assert "claim" not in s
    page(http, "/signup")
    assert rendered[-1][1]["claim_xp"] is None


def test_pending_claim_that_fails_at_signup_flashes_the_failure(
    flask_app, http, cyd_game, rendered
):
    http.post("/claim", data={"token": "tok-Cyd"})
    with flask_app.app_context():  # someone else claimed it in the meantime
        db.session.execute(db.update(Participant).values(claim_hash=None))
        db.session.commit()
    page(http, "/signup")
    assert rendered[-1][1]["claim_xp"] is None
    form = {"username": "Neo", "email": "neo@example.com", "password": "correct horse"}
    http.post("/signup", data=form)
    assert flashes(http) == [
        ("success", t("flash.signed_up", username="Neo")),
        ("error", t("flash.claim_failed")),
    ]


@pytest.mark.parametrize(
    "case", ["unknown", "expired", "claimed", "host", "already_in", "non_ascii", "too_long", "none"]
)
def test_claim_refused(flask_app, host_id, ana, make_user, case):
    token = "tok-Cyd"
    if case == "expired":
        recent_game(flask_app, host_id, anon("Cyd", 1, right(0)), hours_ago=25)
    elif case == "already_in":
        recent_game(
            flask_app, host_id, player("Ana", 1, right(0), user_id=ana), anon("Cyd", 2, right(1))
        )
    elif case == "too_long":
        token = "t" * 65
        recent_game(flask_app, host_id, anon("Cyd", 1, right(0), token=token))
    else:
        recent_game(flask_app, host_id, anon("Cyd", 1, right(0)))
    if case == "claimed":
        client_for(flask_app, make_user("bob")).post("/claim", data={"token": token})
    who = host_id if case == "host" else ana
    before = account(flask_app, who)
    data = {
        "unknown": {"token": "tok-Nobody"},
        "non_ascii": {"token": "tök-Cyd"},
        "none": {},
    }.get(case, {"token": token})
    http = client_for(flask_app, who)
    resp = http.post("/claim", data=data)
    assert (resp.status_code, resp.headers["Location"]) == (302, "/profile#claimed")
    assert flashes(http) == [("error", t("flash.claim_failed"))]
    assert account(flask_app, who) == before


def test_claim_needs_post(http):
    assert http.get("/claim").status_code == 405


@pytest.fixture
def csrf_app():
    # SocketIO is a singleton: re-initialising it would swap the server the socket tests use.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socketio, "init_app", lambda *a, **k: None)
        app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = True
    return app


def test_claim_needs_a_csrf_token(csrf_app):
    http = csrf_app.test_client()
    assert http.post("/claim", data={"token": "tok-Cyd"}).status_code == 400
    html = http.get("/play").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)  # the claim form
    resp = http.post("/claim", data={"token": "tok-Cyd", "csrf_token": token})
    assert (resp.status_code, resp.headers["Location"]) == (302, "/signup#claimed")


@pytest.fixture
def limited_app():
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(limiter, "enabled", False)
        mp.setattr(config.TestingConfig, "RATELIMIT_ENABLED", True)
        mp.setattr(socketio, "init_app", lambda *a, **k: None)
        app = create_app("testing")
        assert limiter.enabled
        limiter.reset()
        yield app


def test_a_full_room_can_claim_at_once_but_not_without_limit(limited_app):
    http = limited_app.test_client()
    for _ in range(120):
        assert http.post("/claim", data={"token": "x"}).status_code == 302
    assert http.post("/claim", data={"token": "x"}).status_code == 429


# ---- profiles ------------------------------------------------------------------------------


def test_profile_is_public_and_case_insensitive(flask_app, http, ana, rendered):
    html = page(http, "/u/aNA")
    name, ctx = rendered[-1]
    assert name == "profile/show.html" and ctx["user"].id == ana and ctx["is_me"] is False
    assert ctx["level"] == {"xp": 0, "level": 1, "title": "rookie", "into": 0, "needed": 100}
    assert ctx["streak"] == 0
    assert ctx["badges"] == [{"code": c, "earned_at": None} for c in BADGES]
    assert ctx["stats"] == {
        "games": 0,
        "wins": 0,
        "accuracy": None,
        "best_categories": [],
        "recent": [],
    }
    assert ">Ana<" in html


def test_unknown_profile_is_404(http, ana):
    assert http.get("/u/nobody").status_code == 404
    assert http.get("/u/").status_code == 404


def test_profile_and_leaderboard_never_show_an_email(flask_app, http, ana, host_id):
    recent_game(flask_app, host_id, player("Ana", 1, right(0), user_id=ana), hours_ago=0)
    pages = [page(http, "/u/ana"), page(http, "/leaderboard")]
    me = client_for(flask_app, ana)
    pages += [page(me, "/u/ana"), page(me, "/leaderboard")]
    for html in pages:
        assert "ana.private" not in html and "mail.test" not in html
        assert "hana@example.com" not in html


def test_own_profile(flask_app, ana, rendered):
    html = page(client_for(flask_app, ana), "/u/ana")
    assert rendered[-1][1]["is_me"] is True
    assert t("profile.recent_empty_me") in html.replace("&#39;", "'")


def test_badges_earned_and_locked(flask_app, http, ana, host_id, rendered):
    five = [right(q) for q in range(5)]
    save(flask_app, record(host_id, [player("Ana", 1, *five, user_id=ana)], n_questions=5))
    html = page(http, "/u/ana")
    badges = rendered[-1][1]["badges"]
    assert [b["code"] for b in badges] == list(BADGES)
    assert [b["earned_at"] for b in badges] == [None, T0, T0, T0, None]  # alone: no first_win
    assert html.count("badge-card is-earned") == 3 and html.count("badge-card is-locked") == 2
    assert t("profile.badges_count", earned=3, total=5) in html


def played(flask_app, host_id, user_id, category, n, correct, i, *, rank=1, others=1, **kw):
    """Save game number `i` (title G<i>, ended T0 + i minutes) in which the user answers `n`
    questions from `first_q` and gets the first `correct` of them right."""
    first_q = kw.pop("first_q", 0)
    answers = [right(q) if q - first_q < correct else wrong(q) for q in range(first_q, n)]
    me = player("Ana", rank, *answers, first_q=first_q, user_id=user_id)
    if "score" in kw:
        me["score"] = kw.pop("score")
    crowd = [me] + [anon(f"P{k}", rank + 1 + k) for k in range(others)]
    rec = record(
        kw.pop("host", host_id),
        crowd,
        n_questions=n,
        category=category,
        title=f"G{i}",
        ended_at=T0 + timedelta(minutes=i),
    )
    save(flask_app, rec)


def test_profile_stats(flask_app, http, ana, host_id, rendered):
    games = [
        ("science", 5, 4, {}),  # win
        ("science", 5, 4, {"rank": 2, "others": 2}),
        ("art", 5, 0, {"score": 0}),  # rank 1 with no score: not a win
        ("history", 5, 4, {"others": 0}),  # rank 1 alone: not a win
        ("geography", 6, 5, {"first_q": 1}),  # joined late: 5 answerable; win
        ("math", 4, 4, {"rank": 3, "others": 2}),  # under 5 questions: no category row
        ("science", 5, 0, {"host": ana}),  # Ana hosted it: not counted at all
        (None, 2, 2, {}),  # demo quiz: counted, no category; win
    ]
    for i, (category, n, correct, kw) in enumerate(games):
        played(flask_app, host_id, ana, category, n, correct, i, **kw)
    page(http, "/u/ana")
    stats = rendered[-1][1]["stats"]
    assert (stats["games"], stats["wins"]) == (7, 3)
    assert stats["accuracy"] == 74  # 23 of 31
    assert stats["best_categories"] == [
        {"category": "geography", "accuracy": 100, "questions": 5},
        {"category": "science", "accuracy": 80, "questions": 10},  # tie: more questions first
        {"category": "history", "accuracy": 80, "questions": 5},
    ]  # art (0%) is 4th: only 3 are shown
    assert [g["title"] for g in stats["recent"]] == ["G7", "G5", "G4", "G3", "G2"]
    newest = stats["recent"][0]
    assert set(newest) == {"title", "rank", "player_count", "score", "xp_earned", "ended_at"}
    assert (newest["rank"], newest["player_count"], newest["ended_at"]) == (
        1,
        2,
        T0 + timedelta(minutes=7),
    )
    assert newest["xp_earned"] == 50  # 2 x 20 + taking part


def test_profile_escapes_game_titles(flask_app, http, ana, host_id):
    rec = record(host_id, [player("Ana", 1, right(0), user_id=ana)], title="<script>x()</script>")
    save(flask_app, rec)
    html = page(client_for(flask_app, ana), "/u/ana")  # recent games show only to their owner
    assert "<script>x()" not in html and "&lt;script&gt;x()" in html
    assert "x()" not in page(http, "/u/ana")  # others never see the titles


def streak_line(html):
    return re.search(r'<p class="streak[^"]*">(.*?)</p>', html, re.S).group(1)


def test_current_streak_lapses_after_a_missed_day(flask_app, http, ana, rendered):
    today = utcnow().date()
    set_account(flask_app, ana, daily_streak=4, last_played_on=today - timedelta(days=1))
    assert t("profile.streak", count=4) in streak_line(page(http, "/u/ana"))
    assert rendered[-1][1]["streak"] == 4
    set_account(flask_app, ana, last_played_on=today - timedelta(days=2))
    assert t("profile.streak_none") in streak_line(page(http, "/u/ana"))
    assert rendered[-1][1]["streak"] == 0


def test_profile_redirects(flask_app, http, ana):
    resp = http.get("/profile")
    assert resp.status_code == 302 and resp.headers["Location"] == "/login?next=%2Fprofile"
    resp = client_for(flask_app, ana).get("/profile")
    assert (resp.status_code, resp.headers["Location"]) == (302, "/u/Ana")


def count_selects(flask_app, http, path):
    from sqlalchemy import event

    statements = []
    with flask_app.app_context():
        engine = db.engine
    listen = lambda *a: statements.append(a[2])  # noqa: E731
    event.listen(engine, "before_cursor_execute", listen)
    try:
        page(http, path)
    finally:
        event.remove(engine, "before_cursor_execute", listen)
    return sum(s.lstrip().upper().startswith("SELECT") for s in statements)


def test_profile_and_leaderboard_queries_do_not_grow_with_data(flask_app, ana, host_id, make_user):
    http = client_for(flask_app, ana)
    empty = (
        count_selects(flask_app, http, "/u/ana"),
        count_selects(flask_app, http, "/leaderboard"),
    )
    others = [make_user(f"user{i}") for i in range(8)]
    for i in range(6):
        crowd = [player("Ana", 1, right(0), right(1), user_id=ana)]
        crowd += [player(f"U{k}", 2 + k, right(0), user_id=u) for k, u in enumerate(others)]
        save(flask_app, record(host_id, crowd, title=f"G{i}", ended_at=utcnow()))
    full = (
        count_selects(flask_app, http, "/u/ana"),
        count_selects(flask_app, http, "/leaderboard"),
    )
    # /leaderboard asks for the "me" row only when the user is not in the list.
    assert full[0] == empty[0] <= 6 and full[1] <= empty[1] <= 4, (empty, full)


# ---- leaderboard ---------------------------------------------------------------------------


def board_game(flask_app, host_id, ended_at, xp_by_user):
    """A saved game written directly: {user_id or None: xp_earned}."""
    with flask_app.app_context():
        game = GameSession(
            host_id=host_id,
            join_code="123456",
            title="Board",
            quiz_snapshot=[],
            question_count=1,
            questions_played=1,
            player_count=len(xp_by_user),
            started_at=ended_at - timedelta(minutes=5),
            ended_at=ended_at,
        )
        for rank, (user_id, xp) in enumerate(xp_by_user.items(), 1):
            game.participants.append(
                Participant(
                    user_id=user_id,
                    nickname=f"P{rank}",
                    score=0,
                    rank=rank,
                    correct_count=0,
                    first_question=0,
                    xp_earned=xp,
                    joined_at=ended_at,
                )
            )
        db.session.add(game)
        db.session.commit()


def board(flask_app, year=2026, month=12, limit=50):
    with flask_app.app_context():
        return [
            (r["rank"], r["username"], r["xp"]) for r in monthly_leaderboard(year, month, limit)
        ]


def rank_of(flask_app, user_id, year=2026, month=12):
    with flask_app.app_context():
        return monthly_rank(db.session.get(User, user_id), year, month)


def test_leaderboard_counts_one_utc_month(flask_app, make_user, host_id):
    ana, bob = make_user("ana"), make_user("bob")
    plus_two = timezone(timedelta(hours=2))
    for ended, xp in [
        (datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC), 1000),  # November
        (datetime(2026, 12, 1, 1, 0, tzinfo=plus_two), 1000),  # still November in UTC
        (datetime(2026, 12, 1, 0, 0, tzinfo=UTC), 1),
        (datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC), 2),
        (datetime(2027, 1, 1, 0, 0, tzinfo=UTC), 1000),  # January
    ]:
        board_game(flask_app, host_id, ended, {ana: xp, bob: xp * 2})
    assert board(flask_app) == [(1, "bob", 6), (2, "ana", 3)]
    assert board(flask_app, 2026, 11) == [(1, "bob", 4000), (2, "ana", 2000)]
    assert board(flask_app, 2027, 1) == [(1, "bob", 2000), (2, "ana", 1000)]
    assert rank_of(flask_app, ana) == {"rank": 2, "xp": 3}


def test_leaderboard_ranks_ties_and_leaves_out_zero_and_own_games(flask_app, make_user, host_id):
    users = {name: make_user(name) for name in ("dan", "Bob", "ana", "cyd", "eve", "zoe")}
    day = datetime(2026, 12, 10, tzinfo=UTC)
    board_game(flask_app, host_id, day, {users["ana"]: 100, users["Bob"]: 100, None: 500})
    board_game(flask_app, host_id, day, {users["cyd"]: 50, users["dan"]: 50, users["eve"]: 10})
    board_game(flask_app, host_id, day, {users["zoe"]: 0})
    # zoe hosted this one: its XP never counts (save_game gives a host 0 anyway).
    board_game(flask_app, users["zoe"], day, {users["zoe"]: 900, users["eve"]: 5})
    assert board(flask_app) == [
        (1, "ana", 100),
        (1, "Bob", 100),  # ties list by username, ignoring case
        (3, "cyd", 50),
        (3, "dan", 50),
        (5, "eve", 15),
    ]
    assert rank_of(flask_app, users["dan"]) == {"rank": 3, "xp": 50}
    assert rank_of(flask_app, users["zoe"]) is None
    assert rank_of(flask_app, host_id) is None


def test_leaderboard_row_shape(flask_app, make_user, host_id):
    ana = make_user("ana")
    set_account(flask_app, ana, xp=4500, level=10)
    board_game(flask_app, host_id, datetime(2026, 12, 10, tzinfo=UTC), {ana: 70})
    with flask_app.app_context():
        assert monthly_leaderboard(2026, 12) == [
            {"rank": 1, "user_id": ana, "username": "ana", "level": 10, "title": "expert", "xp": 70}
        ]


@pytest.fixture
def crowded(flask_app, make_user, host_id):
    """51 players this month with 1000, 999, ... 950 XP, then zed with 5 and nox with none."""
    now = utcnow()
    top = {make_user(f"p{i:02d}"): 1000 - i for i in range(51)}
    zed, nox = make_user("zed"), make_user("nox")
    board_game(flask_app, host_id, now, {**top, zed: 5})
    last_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - timedelta(
        seconds=1
    )
    board_game(flask_app, host_id, last_month, {nox: 10_000, zed: 10_000})
    return list(top), zed, nox


def test_leaderboard_page(flask_app, http, crowded, rendered):
    top, zed, nox = crowded
    html = page(http, "/leaderboard")
    name, ctx = rendered[-1]
    now = utcnow()
    assert name == "profile/leaderboard.html"
    assert ctx["month"] == now.date().replace(day=1)
    assert len(ctx["rows"]) == 50 and ctx["rows"][-1]["username"] == "p49"
    assert [r["rank"] for r in ctx["rows"]] == list(range(1, 51))
    assert ctx["me"] is None
    assert "p50" not in html and "nox" not in html and "zed" not in html
    assert 'href="/u/p00"' in html


@pytest.mark.parametrize("who, me", [("zed", {"rank": 52, "xp": 5}), ("top", None), ("nox", None)])
def test_leaderboard_me_row(flask_app, crowded, rendered, who, me):
    top, zed, nox = crowded
    user_id = {"zed": zed, "top": top[0], "nox": nox}[who]
    html = page(client_for(flask_app, user_id), "/leaderboard")
    assert rendered[-1][1]["me"] == me
    assert ('class="lb-me"' in html) is (me is not None)
    assert (t("leaderboard.not_ranked").replace("'", "&#39;") in html) is (who == "nox")


def test_empty_leaderboard(http, rendered):
    html = page(http, "/leaderboard")
    assert rendered[-1][1]["rows"] == [] and rendered[-1][1]["me"] is None
    assert f'id="empty-title" class="empty-state__title">{t("leaderboard.empty_heading")}<' in html


# ---- header --------------------------------------------------------------------------------


def test_header_shows_leaderboard_for_everyone_and_level_for_users(flask_app, http, ana):
    html = page(http, "/")
    assert 'href="/leaderboard"' in html and t("nav.leaderboard") in html
    assert "lv-chip" not in html
    set_account(flask_app, ana, xp=300, level=3)
    html = page(client_for(flask_app, ana), "/")
    assert 'href="/leaderboard"' in html
    chip = re.search(r'<a class="site-nav__user" href="/profile"[^>]*>(.*?)</a>', html, re.S)
    assert chip and f'<span class="lv-chip">{t("nav.level", level=3)}</span>' in chip.group(1)
    assert t("nav.profile_label", username="Ana", level=3) in html


def test_header_marks_the_current_page(flask_app, ana):
    http = client_for(flask_app, ana)
    assert 'href="/leaderboard" aria-current="page"' in page(http, "/leaderboard")
    assert re.search(r'class="site-nav__user"[^>]*aria-current="page"', page(http, "/u/ANA"))


def test_signup_page_without_a_claim_has_no_notice(http, rendered):
    page(http, "/signup")
    assert rendered[-1][1]["claim_xp"] is None


def test_deleting_a_report_keeps_the_players_xp_and_badges(flask_app, ana, host_id):
    five = [right(q) for q in range(5)]
    rec = record(host_id, [player("Ana", 1, *five, user_id=ana)], n_questions=5)
    gid, _ = save(flask_app, rec)
    host = client_for(flask_app, host_id)
    assert host.post(f"/history/{gid}/delete").status_code == 302
    assert account(flask_app, ana)[:2] == (125, 2)
    with flask_app.app_context():
        rows = db.session.scalars(select(UserBadge).filter_by(user_id=ana)).all()
        assert len(rows) == 3 and {b.game_session_id for b in rows} == {gid}
        assert profile_stats(db.session.get(User, ana))["games"] == 1  # stats survive too


def test_logout_drops_a_pending_claim(flask_app, ana):
    http = client_for(flask_app, ana)
    with http.session_transaction() as s:
        s["claim"] = "a-token-from-another-player"
    http.post("/logout")
    with http.session_transaction() as s:
        assert "claim" not in s
