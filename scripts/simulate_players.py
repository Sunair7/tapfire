"""Simulate bot players over Socket.IO against a running Tapfire server.

Check mode (default): creates a game, drives the host, plays the demo quiz
with N bots and verifies every score. Exits 1 on any mismatch.

    python scripts/simulate_players.py --bots 40

Demo mode: bots join a game you host in the browser (any quiz) and answer at
random. They learn the right answer when it is revealed and check their own
points, so the scores of your own quizzes are verified too.

    python scripts/simulate_players.py --code 123456 --bots 30
"""

import argparse
import random
import re
import sys
import threading
import time
from pathlib import Path

import requests
import socketio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.data.demo_quiz import DEMO_QUIZ  # noqa: E402
from app.services.scoring import points_for  # noqa: E402

# Check mode hosts the demo quiz, so bots can aim for the right answer 70% of the time.
QUIZ = DEMO_QUIZ["questions"]
ADJECTIVES = "Swift Lucky Brave Clever Sunny Cosmic Turbo Mellow Zippy Witty".split()
ANIMALS = "Otter Falcon Panda Lynx Koala Gecko Moose Raven Tiger Yak".split()
TOLERANCE_MS = 400  # network and thread-scheduling slack between bot clock and server clock


def bot_name(i):
    name = f"{ADJECTIVES[i % 10]} {ANIMALS[i // 10 % 10]}"
    return name if i < 100 else f"{name} {i // 100}"


class Bot:
    def __init__(self, i, url, code, check, rng):
        self.name = bot_name(i)
        self.url, self.code, self.check, self.rng = url, code, check, rng
        self.sio = socketio.Client(reconnection=False)
        self.player_id = None
        self.seen_at = {}  # q -> monotonic time the question arrived
        self.sent = {}  # q -> (choice, elapsed_ms, points, time_limit_ms) as this bot saw them
        self.expected = {}  # q -> (points, correct), worked out when the answer is revealed
        self.results = {}  # q -> this bot's Standing from `results`
        self.final = None
        self.errors = []
        self.warnings = []
        self.done = threading.Event()
        self.duplicate_tester = i == 0
        self.sio.on("question", self.on_question)
        self.sio.on("results", self.on_results)
        self.sio.on("game_over", self.on_game_over)

    def fail(self, message):
        self.errors.append(f"{self.name}: {message}")

    def connect_and_join(self):
        self.sio.connect(self.url, transports=["websocket"], wait_timeout=10)
        ack = self.sio.call("join", {"code": self.code, "nickname": self.name}, timeout=10)
        if not ack.get("ok"):
            raise RuntimeError(f"{self.name} could not join: {ack.get('error')}")
        self.player_id = ack["player_id"]

    def on_question(self, payload):
        if "correct" in payload:
            self.fail("question payload leaked the correct answer")
        self.seen_at[payload["q"]] = time.monotonic()
        limit = payload["time_limit_ms"] / 1000
        delay = self.rng.uniform(0.2, min(limit * 0.5, 4))
        threading.Timer(delay, self.answer, args=(payload,)).start()

    def answer(self, payload):
        q = payload["q"]
        n = len(payload["options"])
        if self.check:
            right = QUIZ[q]["correct"][0]
            wrong = [i for i in range(n) if i != right]
            choice = right if self.rng.random() < 0.7 else self.rng.choice(wrong)
        else:
            choice = self.rng.randrange(n)
        elapsed_ms = int((time.monotonic() - self.seen_at[q]) * 1000)
        ack = self.sio.call("answer", {"q": q, "choice": choice}, timeout=10)
        if not ack.get("ok"):
            self.fail(f"answer to q{q} rejected: {ack.get('error')}")
            return
        self.sent[q] = (choice, elapsed_ms, payload["points"], payload["time_limit_ms"])
        if self.duplicate_tester:
            again = self.sio.call("answer", {"q": q, "choice": choice}, timeout=10)
            if again.get("ok") or again.get("error") not in ("duplicate", "not_open"):
                self.fail(f"duplicate answer to q{q} was not rejected: {again}")

    def on_results(self, payload):
        mine = next((s for s in payload["standings"] if s["id"] == self.player_id), None)
        if mine is None:
            self.fail(f"missing from results of q{payload['q']}")
            return
        q = payload["q"]
        self.results[q] = mine
        if self.check and payload["correct"] != QUIZ[q]["correct"]:
            self.fail(f"results q{q} report the wrong correct answer")
        if q in self.sent:
            choice, elapsed_ms, points, limit_ms = self.sent[q]
            if payload["correct"] is None:  # a poll: a vote scores nothing
                self.expected[q] = (0, False)
            else:
                correct = choice in payload["correct"]
                self.expected[q] = (points_for(points, elapsed_ms, limit_ms, correct), correct)

    def on_game_over(self, payload):
        self.final = next((s for s in payload["standings"] if s["id"] == self.player_id), None)
        self.done.set()

    def verify(self):
        if self.final is None:
            return self.fail("no final standing")
        for q, (points, correct) in self.expected.items():
            got = self.results.get(q)
            if got is None:
                self.fail(f"no result for q{q}")
                continue
            if got["last_correct"] != correct:
                self.fail(f"q{q} correct={got['last_correct']}, expected {correct}")
            _choice, _elapsed, max_points, limit_ms = self.sent[q]
            slack = max_points * TOLERANCE_MS / (2 * limit_ms)
            # The server's clock always sees at least the bot's elapsed time (the question
            # reaches the bot after it is sent; the answer reaches the server after it is sent),
            # so more points than the bot's own clock allows is a real bug. Fewer is delay.
            if got["last_points"] > points + 1:
                self.fail(f"q{q} scored {got['last_points']}, more than the {points} possible")
            elif points - got["last_points"] > slack + 1:
                self.warnings.append(
                    f"{self.name}: q{q} scored {got['last_points']}, its clock said {points} "
                    "(slow delivery: network or a busy CPU)"
                )
        total = sum(r["last_points"] for r in self.results.values())
        if self.final["score"] != total:
            self.fail(f"final score {self.final['score']} != sum of question points {total}")


def create_game(url):
    """Act as a host in a browser would: load the home page, POST /host with its CSRF token."""
    http = requests.Session()
    page = http.get(url + "/", timeout=10).text
    match = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page) or re.search(
        r'value="([^"]+)"[^>]*name="csrf_token"', page
    )
    if not match:
        raise RuntimeError("no csrf_token field on the home page")
    resp = http.post(
        url + "/host",
        data={"csrf_token": match.group(1)},
        headers={"Referer": url + "/"},  # the CSRF check wants it over HTTPS
        allow_redirects=False,
        timeout=10,
    )
    code = resp.headers.get("Location", "").rstrip("/").rsplit("/", 1)[-1]
    if resp.status_code != 302 or not code.isdigit():
        raise RuntimeError(f"POST /host failed: {resp.status_code}")
    cookie = "; ".join(f"{k}={v}" for k, v in http.cookies.items())
    return code, cookie


def run_host(url, code, cookie, bots):
    host = socketio.Client(reconnection=False)
    results = threading.Event()
    tally = {}

    def on_results(payload):
        tally.update(payload)
        results.set()

    host.on("results", on_results)
    host.connect(url, headers={"Cookie": cookie}, transports=["websocket"], wait_timeout=10)
    ack = host.call("host_join", {"code": code}, timeout=10)
    if not ack.get("ok"):
        raise RuntimeError(f"host_join failed: {ack}")
    lobby = ack["state"]["lobby"]
    if lobby["count"] != len(bots):
        raise RuntimeError(f"lobby shows {lobby['count']} players, expected {len(bots)}")
    action = "start"
    for q in range(len(QUIZ)):
        results.clear()
        opened = time.monotonic()
        ack = host.call(action, {}, timeout=10)
        if not ack.get("ok"):
            raise RuntimeError(f"host {action} failed: {ack}")
        if not results.wait(QUIZ[q]["time_limit"] + 5):
            raise RuntimeError(f"no results for q{q}")
        took = time.monotonic() - opened
        answered = f"{tally['answered']}/{tally['eligible']}"
        print(f"  q{q + 1}: {answered} answered, closed in {took:.1f}s")
        action = "next"
    host.call("next", {}, timeout=10)  # after the last question: game_over
    return host


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:5000")
    parser.add_argument("--bots", type=int, default=30)
    parser.add_argument("--code", help="join this game (demo mode) instead of checking")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    url = args.url.rstrip("/")
    check = args.code is None

    code, cookie = (None, None) if not check else create_game(url)
    code = args.code or code
    bots = [Bot(i, url, code, check, random.Random(args.seed + i)) for i in range(args.bots)]

    joiners = [threading.Thread(target=b.connect_and_join) for b in bots]
    for t in joiners:
        t.start()
    for t in joiners:
        t.join()
    joined = [b for b in bots if b.player_id]
    print(f"{len(joined)}/{len(bots)} bots joined game {code}")

    if not check:
        print("Bots are answering. Drive the game from the host screen; Ctrl+C to stop.")
        for b in bots:
            b.done.wait()
            b.verify()
        for b in bots:
            b.sio.disconnect()
        errors = [e for b in bots for e in b.errors]
        for line in [w for b in bots for w in b.warnings]:
            print("WARN", line)
        for line in errors:
            print("FAIL", line)
        print(f"{'FAIL' if errors else 'PASS'}: game over, {len(joined)} bots checked their scores")
        return 1 if errors else 0

    started = time.monotonic()
    host = run_host(url, code, cookie, joined)
    for b in bots:
        if not b.done.wait(10):
            b.fail("never received game_over")
        b.verify()
    took = time.monotonic() - started
    leavers = [threading.Thread(target=c.disconnect) for c in [host] + [b.sio for b in bots]]
    for t in leavers:
        t.start()
    for t in leavers:
        t.join()

    errors = [e for b in bots for e in b.errors]
    if len(joined) != len(bots):
        errors.append(f"only {len(joined)} of {len(bots)} bots joined")
    finals = sorted((b.final for b in bots if b.final), key=lambda s: s["rank"])
    scores = [s["score"] for s in finals]
    if scores != sorted(scores, reverse=True):
        errors.append("final standings are not sorted by score")
    for line in [w for b in bots for w in b.warnings]:
        print("WARN", line)
    for line in errors:
        print("FAIL", line)
    print(f"{'FAIL' if errors else 'PASS'}: {len(bots)} bots, {len(QUIZ)} questions, {took:.1f}s")
    for s in finals[:3]:
        print(f"  #{s['rank']} {s['nickname']}: {s['score']}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
