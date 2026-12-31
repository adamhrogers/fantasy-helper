"""The check on what really went out (pipeline/app_check.py), on a report the real run saved."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Engine, delete, select, update
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.espn.photos import MIN_BYTES, PHOTO_URL, PNG
from fantasy_helper.pipeline.app_check import AppCheck, check_app
from fantasy_helper.storage.tables import (
    PlayerExternalIdRow,
    PlayerGameStatRow,
    PlayerRow,
    ReportRow,
)
from tests.integration.test_daily_recap import NOW, WED, World
from tests.integration.test_daily_sheets import run_league
from tests.integration.test_stream_calls import streaming_world

pytestmark = pytest.mark.db
PICTURE = PNG + b"x" * MIN_BYTES


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


@pytest.fixture
def world(session: Session) -> World:
    """A saved report, with an ESPN number for every player."""
    world = streaming_world(session)
    run_league(session, world.league, NOW)
    session.execute(delete(PlayerExternalIdRow).where(PlayerExternalIdRow.source == "espn"))
    for i, player_id in enumerate(session.scalars(select(PlayerRow.id)).all()):
        session.add(
            PlayerExternalIdRow(
                source="espn", external_id=str(1000 + i), player_id=player_id,
                match_method="primary",
            )
        )  # fmt: skip
    session.flush()
    return world


def look(
    session: Session, user_id: UUID, answer: Callable[[httpx.Request], httpx.Response]
) -> AppCheck:
    @contextmanager
    def same_session() -> Iterator[Session]:
        yield session

    return check_app(
        same_session,
        lambda: _http.make_client(transport=httpx.MockTransport(answer)),
        user_id=user_id,
    )


def good(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=PICTURE)


def test_a_good_report_has_nothing_to_say(session: Session, world: World) -> None:
    found = look(session, world.league.user_id, good)
    assert found.leagues == 1
    assert found.players > 5
    assert found.problems() == []


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404),
        httpx.Response(200, content=PNG + b"empty"),  # a picture with nothing in it
        httpx.Response(200, content=b"<html>" + b"x" * MIN_BYTES),
    ],
)
def test_a_photo_that_isnt_there_is_named_here_and_only_counted_for_the_phone(
    session: Session, world: World, answer: httpx.Response
) -> None:
    number = session.scalars(
        select(PlayerExternalIdRow.external_id).where(
            PlayerExternalIdRow.player_id == world.players["A"]
        )
    ).one()
    found = look(
        session,
        world.league.user_id,
        lambda r: answer if f"/{number}.png" in str(r.url) else good(r),
    )
    assert found.no_photo == ("Player A",)
    assert found.problems() == ["in the app, 1 player(s) have no photo"]
    assert "Player" not in found.detail()


def test_a_player_espn_has_no_number_for_has_no_photo(session: Session, world: World) -> None:
    session.execute(
        delete(PlayerExternalIdRow).where(PlayerExternalIdRow.player_id == world.players["B"])
    )
    assert look(session, world.league.user_id, good).no_photo == ("Player B",)


def test_the_rest_of_season_players_photos_are_checked_too(session: Session, world: World) -> None:
    stranger = {"player_id": str(uuid4()), "name": "Breakout Player"}
    add = {
        "recommendation_id": str(uuid4()), "add": stranger, "gain": 2.0, "ahead": 0.6,
        "drop": {"player_id": str(world.players["A"]), "name": "Player A"},
    }  # fmt: skip
    change_screen(session, lambda s: {**s, "season": {"moves": [add], "judged": 1}})
    assert look(session, world.league.user_id, good).no_photo == ("Breakout Player",)


def test_claudes_own_adds_photo_is_checked_too(session: Session, world: World) -> None:
    pick = {"player_id": str(uuid4()), "name": "Hunch Player", "projected": 80.5, "games": 3}
    agent = {
        "recommendation_id": str(uuid4()), "pick": pick, "numbers": pick, "points": True,
        "day": "2026-11-05", "last": "2026-11-11", "confidence": "medium",
        "reasons": [{"text": "He plays."}], "against": {"text": "He may not."},
        "offered": 1, "considered": 1,
    }  # fmt: skip
    change_screen(session, lambda s: {**s, "agent": agent})
    assert look(session, world.league.user_id, good).no_photo == ("Hunch Player",)


@pytest.mark.parametrize("status", [503, 403])
def test_a_photo_server_that_wont_answer_says_nothing_about_the_photos(
    session: Session, world: World, status: int
) -> None:
    found = look(session, world.league.user_id, lambda _r: httpx.Response(status))
    assert found.photos_unknown == found.players
    assert found.problems() == []
    assert "couldn't be asked" in found.detail()


def change_screen(session: Session, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    row = session.scalars(select(ReportRow).where(ReportRow.screen.is_not(None))).one()
    new = change(dict(row.screen or {}))
    session.execute(update(ReportRow).where(ReportRow.id == row.id).values(screen=new))
    session.expire_all()


def no_range_for_the_first(screen: dict[str, Any]) -> dict[str, Any]:
    first, *others = screen["night"]["mine"]
    bare = {**first, "low": None, "high": None, "mark": None, "usual": None}
    return {**screen, "night": {**screen["night"], "mine": [bare, *others], "top": []}}


def test_a_player_who_played_with_no_range_is_caught(session: Session, world: World) -> None:
    # What the 2026-12-28 report held for Joel Embiid: a score, and no range or mark.
    change_screen(session, no_range_for_the_first)
    found = look(session, world.league.user_id, good)
    assert len(found.no_range) == 1
    assert found.problems() == ["in the app, 1 player(s) played but have no usual range"]


def test_a_first_game_has_no_range_by_design_and_is_no_warning(
    session: Session, world: World
) -> None:
    change_screen(session, no_range_for_the_first)
    session.execute(delete(PlayerGameStatRow).where(PlayerGameStatRow.game_date < WED))
    found = look(session, world.league.user_id, good)
    assert (found.no_range, found.first_games) == ((), 1)
    assert found.problems() == []


def test_a_player_espn_never_photographed_warns_once(session: Session, world: World) -> None:
    session.execute(
        delete(PlayerExternalIdRow).where(PlayerExternalIdRow.player_id == world.players["B"])
    )
    today = session.scalars(select(ReportRow).where(ReportRow.screen.is_not(None))).one()
    copy = {c.key: getattr(today, c.key) for c in ReportRow.__table__.columns}
    session.add(
        ReportRow(**{**copy, "id": uuid4(), "for_date": today.for_date - timedelta(days=1)})
    )
    session.flush()
    found = look(session, world.league.user_id, good)
    assert found.no_photo == ("Player B",)  # `fh report check` still names him
    assert found.problems() == []
    # Many at once is never just that.
    gone = look(session, world.league.user_id, lambda _r: httpx.Response(404))
    assert gone.problems() == [f"in the app, {gone.players} player(s) have no photo"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"mode": "lock_in", "locks": None}, "1 league report(s) can't be drawn as a screen"),
        ({"night": None}, "1 league(s) have no recap of last night"),
    ],
)
def test_a_screen_the_app_shows_without_a_part_is_caught(
    session: Session, world: World, change: dict[str, Any], problem: str
) -> None:
    change_screen(session, lambda screen: {**screen, **change})
    assert look(session, world.league.user_id, good).problems() == [f"in the app, {problem}"]


def test_a_report_the_app_cant_draw_is_caught(session: Session, world: World) -> None:
    session.execute(update(ReportRow).values(screen={"mode": "not a mode"}))
    session.expire_all()
    found = look(session, world.league.user_id, good)
    assert found.problems() == ["in the app, 1 league report(s) can't be drawn as a screen"]


def test_a_check_that_breaks_is_a_warning_and_never_raises() -> None:
    @contextmanager
    def down() -> Iterator[Session]:
        raise RuntimeError("password in here")
        yield

    found = check_app(down, _http.make_client, user_id=uuid4())
    assert found.problems() == ["the saved report couldn't be checked (RuntimeError)"]


def test_the_address_checked_is_the_one_the_app_asks_for() -> None:
    app = (Path(__file__).parents[2] / "web/src/lib/players.ts").read_text()
    path = PHOTO_URL.removeprefix("https://a.espncdn.com").replace("{id}", "${espnId}")
    assert "PHOTO_ORIGIN = 'https://a.espncdn.com'" in app
    assert path in app
