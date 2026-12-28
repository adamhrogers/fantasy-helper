"""Saving RatBall's projections: what is asked, what is kept, and that a sign-in survives.
(ADR 0060)

The answers are made up, in the shape seen on 2026-12-27: the repo is public, so RatBall's numbers
can't be in it."""

import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from fantasy_helper.adapters._http import make_client
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.records import TeamRecord
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.domain.users import Role, User
from fantasy_helper.pipeline.ratball import (
    RATE_LIMIT_SECONDS,
    SECONDS_BETWEEN,
    RatballResult,
    save_projections,
)
from fantasy_helper.storage.raw_store import LocalRawStore, RawStoreUnavailableError
from fantasy_helper.storage.repositories import credentials, league_data, leagues, users
from fantasy_helper.storage.tables import UserRow

pytestmark = pytest.mark.db

KEY = bytes(range(32))
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
BASIS = {"ratball": "RatBall projections (as of 2026-12-29)", "darko": "DARKO projections"}

type Answer = Callable[[dict[str, Any]], httpx.Response | None]


class At:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class World:
    """An owner with one ESPN league of two teams and one Sleeper league, and a made-up RatBall
    that replaces the refresh token every time, as OAuth servers may."""

    def __init__(self, engine: Engine, tmp_path: Path) -> None:
        self.engine = engine
        self.store = LocalRawStore(tmp_path / "raw")
        self.now = NOW
        self.key = KEY
        self.seconds = 0.0
        self.takes = 0.0  # seconds an answer takes
        self.token = "first"  # noqa: S105 (made up)
        self.asked: list[dict[str, Any]] = []
        self.answer: Answer = lambda _asked: None
        self.events = False  # answer as an event stream
        self.user = User(
            email="ratball@example.com", display_name="A", timezone="America/New_York",
            role=Role.OWNER,
        )  # fmt: skip
        with self.transaction() as session:
            users.create(session, self.user)
        self.add_league("77", "Made up")
        self.add_league("77", "Made up", Platform.SLEEPER)

    def add_league(self, external_id: str, name: str, platform: Platform = Platform.ESPN) -> None:
        with self.transaction() as session:
            league, _ = leagues.upsert(session, League(
                user_id=self.user.id, platform=platform, external_id=external_id, season=2027,
                name=name,
            ))  # fmt: skip
            league_data.upsert_teams(session, league.id, [
                TeamRecord(external_id="1", name="One"), TeamRecord(external_id="2", name="Two"),
            ])  # fmt: skip

    def transaction(self) -> AbstractContextManager[Session]:
        @contextmanager
        def begin() -> Iterator[Session]:
            with Session(self.engine) as session, session.begin():
                yield session

        return begin()

    def connect(self) -> None:
        with self.transaction() as session:
            credentials.save_ratball(session, self.user.id, SecretStr(self.token), KEY)

    def saved_token(self) -> str | None:
        with self.transaction() as session:
            token = credentials.load_ratball(session, self.user.id, KEY)
        return token.get_secret_value() if token else None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            form = parse_qs(request.content.decode())
            if form["refresh_token"] != [self.token]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.token += "+"
            return httpx.Response(200, json={"access_token": "a", "refresh_token": self.token})
        assert request.headers["authorization"] == "Bearer a"
        body = json.loads(request.content)
        if body["method"] == "initialize":
            return httpx.Response(
                200, headers={"mcp-session-id": "s1"},
                json={"jsonrpc": "2.0", "id": body["id"],
                      "result": {"protocolVersion": "2025-06-18"}},
            )  # fmt: skip
        assert request.headers["mcp-session-id"] == "s1"
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        asked = body["params"]["arguments"]
        self.asked.append(asked)
        self.seconds += self.takes
        special = self.answer(asked)
        if special is not None:
            return special
        message = tool(body["id"], roster(asked))
        if self.events:
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                content=f": hi\r\n\r\nevent: message\r\ndata: {json.dumps(message)}\r\n\r\n",
            )  # fmt: skip
        return httpx.Response(200, json=message)

    def save(self, **kwargs: Any) -> RatballResult:
        self.asked = []
        self.slept: list[float] = []

        def sleep(seconds: float) -> None:
            self.slept.append(seconds)
            self.seconds += seconds

        return save_projections(
            self.transaction, make_client(transport=httpx.MockTransport(self.handler)),
            store=self.store, user_id=self.user.id, key=self.key, clock=At(self.now),
            monotonic=lambda: self.seconds, sleep=sleep, **kwargs,
        )  # fmt: skip

    def files(self, name: str) -> list[dict[str, Any]]:
        return [
            json.loads(self.store.get(k)) for k in self.store.keys("ratball", f"{name}_rosters")
        ]


def roster(asked: dict[str, Any]) -> dict[str, Any]:
    return {
        "team_id": asked["team"], "stats_basis": BASIS[asked["stats"]],
        "roster": [{"name": "Ada Example", "stats": {"PTS": 20.0}}],
    }  # fmt: skip


def tool(request_id: int, payload: dict[str, Any], *, error: bool = False) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0", "id": request_id,
        "result": {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": error},
    }  # fmt: skip


@pytest.fixture
def world(engine: Engine, tmp_path: Path) -> Iterator[World]:
    """Really committed, since the sign-in is saved in a transaction of its own. So it's removed
    by hand afterwards."""
    made = World(engine, tmp_path)
    yield made
    with made.transaction() as session:
        session.execute(delete(UserRow).where(UserRow.id == made.user.id))


def test_someone_who_never_connected_hears_nothing(world: World) -> None:
    result = world.save()
    assert not result.signed_in
    assert result.problems() == []
    assert world.asked == []


@pytest.mark.parametrize("events", [False, True])
def test_every_espn_team_is_saved_under_both_sources(world: World, events: bool) -> None:
    world.connect()
    world.events = events
    result = world.save()
    assert (result.due, result.saved, result.failure) == (4, 4, None)
    assert result.problems() == []
    assert [(a["platform"], a["team"], a["stats"]) for a in world.asked] == [
        ("espn", "1", "ratball"), ("espn", "1", "darko"),
        ("espn", "2", "ratball"), ("espn", "2", "darko"),
    ]  # fmt: skip
    assert world.slept == pytest.approx([SECONDS_BETWEEN] * 3)  # inside 30 a minute
    for name in ("ratball", "darko"):
        (saved,) = world.files(name)
        assert [r["team"] for r in saved["rosters"]] == ["1", "2"]
        text = saved["rosters"][0]["answer"]["result"]["content"][0]["text"]
        assert json.loads(text)["stats_basis"] == BASIS[name]


def test_the_new_sign_in_is_saved_even_when_everything_after_it_fails(world: World) -> None:
    """The old one stops working the moment RatBall answers, so losing the new one would mean
    signing in by hand again."""
    world.connect()
    world.answer = lambda _asked: httpx.Response(500)
    result = world.save()
    assert result.saved == 0
    assert world.saved_token() == world.token == "first+"
    world.answer = lambda _asked: None
    assert world.save().saved == 4


def test_a_second_run_the_same_day_asks_for_nothing(world: World) -> None:
    world.connect()
    world.save()
    world.now = NOW + timedelta(hours=3)
    again = world.save()
    assert (again.due, again.failure) == (0, None)
    assert again.problems() == []
    assert world.asked == []
    world.now = NOW + timedelta(days=1)
    assert world.save().saved == 4
    assert len(world.files("darko")) == 2


def test_a_blip_is_asked_again_once(world: World) -> None:
    world.connect()
    failed: list[str] = []

    def once(asked: dict[str, Any]) -> httpx.Response | None:
        if asked["team"] == "1" and not failed:
            failed.append("x")
            return httpx.Response(503)
        return None

    world.answer = once
    result = world.save()
    assert (result.saved, result.failure) == (4, None)
    assert len(world.asked) == 5


def test_numbers_from_another_source_are_never_saved_as_this_one(world: World) -> None:
    world.connect()

    def mixed_up(asked: dict[str, Any]) -> httpx.Response | None:
        if asked["stats"] == "darko":
            return httpx.Response(200, json=tool(
                len(world.asked) + 1, roster(asked) | {"stats_basis": "2026-2027 NBA season"}
            ))  # fmt: skip
        return None

    world.answer = mixed_up
    result = world.save()
    assert result.failure is FailureKind.FORMAT_CHANGED
    assert result.saved == 2
    assert world.files("darko") == []
    assert "2 of 4 team projections missing" in result.problems()[0]


def test_a_tool_that_failed_is_not_saved_as_an_answer(world: World) -> None:
    world.connect()
    world.answer = lambda _asked: httpx.Response(200, json=tool(
        len(world.asked) + 1, {"message": "One's roster is private"}, error=True
    ))  # fmt: skip
    result = world.save()
    assert (result.saved, result.failure) == (0, FailureKind.BAD_RESPONSE)
    assert len(world.asked) == 3  # not all four, twice
    assert "private" not in " ".join(result.problems())


def test_a_league_ratball_cant_open_doesnt_cost_the_others(world: World) -> None:
    world.connect()
    world.add_league("11", "A first league")  # by name, so it is asked about first

    def private(asked: dict[str, Any]) -> httpx.Response | None:
        if asked["league_id"] == "11":
            return httpx.Response(200, json=tool(len(world.asked) + 1, {}, error=True))
        return None

    world.answer = private
    result = world.save()
    assert (result.due, result.saved) == (8, 4)
    assert "4 of 8 team projections missing" in result.problems()[0]


def test_a_league_added_later_the_same_day_is_saved_too(world: World) -> None:
    world.connect()
    world.save()
    world.add_league("11", "A new league")
    world.now = NOW + timedelta(hours=1)
    assert world.save().saved == 4
    assert {a["league_id"] for a in world.asked} == {"11"}


def test_told_to_slow_down_it_waits_and_asks_again(world: World) -> None:
    world.connect()
    told: list[int] = []

    def busy(_asked: dict[str, Any]) -> httpx.Response | None:
        told.append(1)
        return httpx.Response(429) if len(told) <= 4 else None

    world.answer = busy
    result = world.save()
    assert (result.saved, result.failure) == (4, None)
    assert sum(s == pytest.approx(RATE_LIMIT_SECONDS) for s in world.slept) == 4


def test_a_slow_ratball_isnt_slowed_down_further(world: World) -> None:
    """Two leagues of ten teams are 40 requests. At 6 seconds an answer they still fit."""
    world.connect()
    for number in range(9):
        world.add_league(str(100 + number), f"League {number}")
    world.takes = 6.0
    result = world.save()
    assert (result.due, result.saved, result.failure) == (40, 40, None)
    assert world.slept == []
    world.now = NOW + timedelta(days=1)
    world.takes = 1.0
    assert world.save().saved == 40
    assert world.slept == pytest.approx([SECONDS_BETWEEN - 1.0] * 39)


def test_a_source_that_cant_be_kept_doesnt_cost_the_other(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.connect()
    put = world.store.put
    tried: list[str] = []

    def failing(**kwargs: Any) -> str:
        tried.append(kwargs["dataset"])
        if kwargs["dataset"] == "ratball_rosters":
            raise RawStoreUnavailableError("down")
        return put(**kwargs)

    monkeypatch.setattr(world.store, "put", failing)
    result = world.save()
    assert tried == ["ratball_rosters", "ratball_rosters", "darko_rosters"]
    assert (result.saved, result.failure) == (2, FailureKind.STORAGE_DOWN)
    assert len(world.files("darko")) == 1


def test_a_sign_in_that_cant_be_read_is_heard_about(world: World) -> None:
    world.connect()
    world.key = bytes(32)
    result = world.save()
    assert result.signed_in
    assert result.problems()


def test_a_stream_that_never_answers_ends_on_time(world: World) -> None:
    """httpx limits each read, not the whole answer, so a server that only says it's alive would
    otherwise hold the job until it's killed."""
    world.connect()

    def alive() -> Iterator[bytes]:
        while True:
            world.seconds += 5
            yield b": still here\n\n"

    world.answer = lambda _asked: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=alive()
    )
    result = world.save()
    assert (result.saved, result.failure) == (0, FailureKind.NETWORK)
    assert len(world.asked) == 3


def test_a_sign_in_that_ran_out_says_what_to_do(world: World) -> None:
    world.connect()
    world.token = "changed elsewhere"  # noqa: S105 (made up)
    result = world.save()
    assert result.failure is FailureKind.AUTH
    assert "connect it again" in result.problems()[0]
    assert world.asked == []


def test_a_sign_in_that_ends_midway_says_what_is_missing(world: World) -> None:
    world.connect()
    world.answer = lambda _asked: httpx.Response(401) if len(world.asked) > 3 else None
    result = world.save()
    assert (result.saved, result.failure) == (3, FailureKind.AUTH)
    (problem,) = result.problems()
    assert "1 of 4 team projections are missing: connect it again" in problem


def test_it_stops_when_ratball_is_down_or_time_runs_out(world: World) -> None:
    world.connect()
    world.answer = lambda _asked: httpx.Response(500)
    world.save()
    assert len(world.asked) == 3
    world.answer = lambda _asked: None
    slow = world.save(seconds=29.0)
    assert (slow.saved, world.asked) == (0, [])
    assert "time ran out" in slow.problems()[0]


def test_disconnecting_forgets_only_ratball(world: World) -> None:
    world.connect()
    with world.transaction() as session:
        assert credentials.remove_ratball(session, world.user.id)
        assert not credentials.remove_ratball(session, world.user.id)
    assert world.saved_token() is None
    assert not world.save().signed_in
