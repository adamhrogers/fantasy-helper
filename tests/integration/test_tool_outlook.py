"""The two tools behind the chat's reasons (ADR 0068), against Postgres: `get_player_outlook` and
`get_rest_of_season`.

The world is test_season_adds': the morning of Thursday 2026-11-05, with a breakout free agent
(Player I) and Filler 2 out. It is committed, because the tool server opens its own sessions.
"""

import dataclasses
import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import League, Platform, ScoringRules
from fantasy_helper.domain.player import Position
from fantasy_helper.engine.season_value import Outlook
from fantasy_helper.facts import season as season_facts
from fantasy_helper.facts.closer_look import NOTE_CHARS
from fantasy_helper.facts.season import SeasonPlayer
from fantasy_helper.facts.weekly import WeeklySheet, load_weekly
from fantasy_helper.mcp_server.scope import load_scope
from fantasy_helper.mcp_server.server import MAX_OUTLOOKS, MAX_RESULT_CHARS, ToolServer
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import (
    InjuryObservationRow,
    PlayerGameStatRow,
    PlayerNewsRow,
    PlayerRow,
    TakeRow,
)
from tests.integration.test_brain_report import db, template
from tests.integration.test_daily_recap import CATEGORY_RULES, NOW, POINTS_RULES, World
from tests.integration.test_season_adds import breakout_world, player

__all__ = ["db", "template"]  # fixtures
pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def from_day_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(season_facts, "FIRST_DAYS", 0)


class Chat:
    """A committed world and the tool server on it."""

    def __init__(self, engine: Engine, scoring: ScoringRules = POINTS_RULES, **kind: Any) -> None:
        self.engine = engine
        with Session(engine) as session, session.begin():
            self.world: World = breakout_world(session, scoring, **kind)
            self.ids: dict[str, UUID] = {
                name: pid
                for pid, name in session.execute(select(PlayerRow.id, PlayerRow.full_name))
            }
            for row in session.scalars(select(PlayerGameStatRow)):
                row.minutes = 31.0
            session.flush()
            session.expunge_all()

    def server(self, now: datetime = NOW) -> ToolServer:
        with Session(self.engine) as session:
            return ToolServer(
                self.engine, load_scope(session, self.world.league.user_id), now=lambda: now
            )

    def news(self, name: str, *notes: tuple[int, str, str]) -> None:
        """Notes of (hours before `NOW`, headline, body)."""
        with Session(self.engine) as session, session.begin():
            for hours, headline, body in notes:
                session.add(PlayerNewsRow(
                    provider="rotowire", external_id=uuid4().hex, player_id=self.ids[name],
                    season=2027, headline=headline, body=body, modified_at=NOW, first_seen_at=NOW,
                    published_at=NOW - timedelta(hours=hours),
                ))  # fmt: skip

    def look(self, *names: str, now: datetime = NOW) -> dict[str, Any]:
        raw = self.server(now).get_player_outlook([str(self.ids[n]) for n in names], None)
        assert len(raw) <= MAX_RESULT_CHARS
        result: dict[str, Any] = json.loads(raw)
        return result

    def season(self) -> dict[str, Any]:
        raw = self.server().get_rest_of_season(None)
        assert len(raw) <= MAX_RESULT_CHARS
        result: dict[str, Any] = json.loads(raw)
        return result


@pytest.fixture
def chat(db: Engine) -> Chat:
    return Chat(db)


@contextmanager
def statements(engine: Engine) -> Iterator[list[str]]:
    sent: list[str] = []

    def listen(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
        sent.append(statement)

    event.listen(engine, "before_cursor_execute", listen)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", listen)


# ----------------------------------------------------------------------- get_player_outlook


def test_an_outlook_holds_the_reasons_behind_the_number(chat: Chat) -> None:
    chat.news("Player I", (2, "Moves\ninto the lineup.", "He\nstarts."), (-2, "From later", "x"))
    (got,) = chat.look("Player I")["players"]

    assert got["name"] == "Player I"
    assert got["next_games"] == ["2026-11-05 vs NYK", "2026-11-06 vs NYK"]
    assert got["games_played"] == 3
    assert got["season_projection_from"] == "ESPN"
    # Three games: 35, 35 and a smaller one. The estimate leans on ESPN's 20 points, so it's lower.
    assert got["average_so_far"]["fantasy_points"] > got["expected_from_here_on"]["fantasy_points"]
    assert set(got["average_so_far"]) == set(got["expected_from_here_on"])
    # Two regulars are out. Everyone else is active.
    assert got["teammates_who_may_not_play"] == [
        {"name": "Filler 2", "status": "out", "note": None, "minutes_a_game": 31,
         "games_missed_in_a_row": 0},
        {"name": "Player J", "status": "out", "note": "hurt in the game", "minutes_a_game": 31,
         "games_missed_in_a_row": 0},
    ]  # fmt: skip
    # Published by now only, on one line each.
    assert got["news"] == [
        {"date": "2026-11-05", "headline": "Moves into the lineup.", "text": "He starts."}
    ]


def test_a_player_is_never_his_own_missing_teammate(chat: Chat) -> None:
    (got,) = chat.look("Filler 2")["players"]
    assert got["status"]["status"] == "out"
    assert [m["name"] for m in got["teammates_who_may_not_play"]] == ["Player J"]
    assert got["season_projection_from"] == "none, a low stand-in"


def test_a_teammate_who_plays_little_or_is_healthy_is_left_out(chat: Chat) -> None:
    with Session(chat.engine) as session, session.begin():
        for name, minutes, status in (("Filler 4", 12.0, "out"), ("Filler 5", 31.0, "active")):
            pid = player(session, chat.world, name)
            session.add(InjuryObservationRow(
                player_id=pid, provider="espn", status=status, note="",
                observed_at=NOW - timedelta(hours=1),
            ))  # fmt: skip
            for row in session.scalars(
                select(PlayerGameStatRow).where(PlayerGameStatRow.player_id == pid)
            ):
                row.minutes = minutes
    (got,) = chat.look("Player I")["players"]
    assert [m["name"] for m in got["teammates_who_may_not_play"]] == ["Filler 2", "Player J"]


def test_todays_game_is_gone_once_it_has_started(chat: Chat) -> None:
    (got,) = chat.look("Player I", now=NOW + timedelta(hours=14))["players"]
    assert got["next_games"] == ["2026-11-06 vs NYK"]


def test_long_news_loses_older_notes_before_any_player(chat: Chat) -> None:
    names = ("Player A", "Player B", "Player C", "Player I")
    assert len(names) == MAX_OUTLOOKS
    for name in names:
        chat.news(name, *((h, f"Note {h}", "word " * 300) for h in (1, 2, 3, 4)))
    out = chat.look(*names)
    assert [p["name"] for p in out["players"]] == list(names)
    assert "truncated" not in out
    shown = out["most_news_shown_a_player"]
    assert shown < 3
    for p in out["players"]:
        assert [n["headline"] for n in p["news"]] == [f"Note {h}" for h in range(1, shown + 1)]
        assert all(len(n["text"]) <= NOTE_CHARS for n in p["news"])


def test_bad_ids_are_refused_and_unknown_ones_named(chat: Chat) -> None:
    server, stranger = chat.server(), str(uuid4())
    with pytest.raises(ToolError, match="1 to 4"):
        server.get_player_outlook([stranger] * 5, None)
    with pytest.raises(ToolError, match="search_players"):
        server.get_player_outlook(["Player I"], None)
    with pytest.raises(ToolError, match="no such league"):
        server.get_player_outlook([stranger], stranger)
    out = json.loads(server.get_player_outlook([stranger], None))
    assert (out["players"], out["unknown_ids"]) == ([], [stranger])


# ----------------------------------------------------------------------- get_rest_of_season


@pytest.mark.parametrize(
    ("scoring", "kind"),
    [
        (POINTS_RULES, {}),
        (POINTS_RULES, {"platform": Platform.SLEEPER, "lock_in": True}),
        (CATEGORY_RULES, {}),
    ],
    ids=["points", "lock-in", "categories"],
)
def test_the_roster_and_free_agents_are_ranked_in_every_kind_of_league(
    db: Engine, scoring: ScoringRules, kind: dict[str, Any]
) -> None:
    chat = Chat(db, scoring, **kind)
    out = chat.season()
    with Session(db) as session:
        ws = load_weekly(session, chat.world.league, now=NOW)
        sheet = season_facts.load_season(
            session, ws, now=NOW, box_scores=nba.box_scores(session, 2027)
        )
    assert sheet is not None
    places = 1 if sheet.points else 2
    want = {str(p.outlook.player_id): round(p.outlook.value, places)
            for p in (*sheet.mine, *sheet.free_agents)}  # fmt: skip
    for group in (out["my_players"], out["free_agents"]):
        assert group
        values = [p["expected_a_game"] for p in group]
        assert values == sorted(values, reverse=True)
        assert values == [want[p["id"]] for p in group]
        assert all(("by_category" in p) is (scoring is CATEGORY_RULES) for p in group)
    assert out["free_agents"][0]["name"] == "Player I"
    assert {p["id"] for p in out["my_players"] if p["engine_may_drop"]} == {
        str(pid) for pid in sheet.droppable
    }
    # Everyone who wasn't judged is counted, with the reason.
    assert out["free_agents_judged"] == len(sheet.free_agents)
    assert out["free_agents_not_judged"] == {
        "out_or_suspended": 1, "under_3_games": sheet.left_out.few_games, "no_game_in_10_days": 1,
        "not_matched_to_this_platform": sheet.left_out.unmatched,
    }  # fmt: skip


def test_a_full_roster_in_nine_categories_loses_free_agents_and_never_my_players(
    db: Engine,
) -> None:
    chat = Chat(db, CATEGORY_RULES)
    server = chat.server()
    loaded = server.season(server.league(None))
    parts = {f"Category {n}": -12.3 for n in range(9)}

    def crowd(what: str, many: int) -> tuple[SeasonPlayer, ...]:
        return tuple(
            SeasonPlayer(
                name=f"{what} with a rather long name {n}",
                outlook=Outlook(uuid4(), (Position.PG, Position.SG), {**parts, "Category 0": -n}),
                games=(-10.25, -10.25, -10.25),
            )
            for n in range(many)
        )

    for roster, split in ((13, True), (20, False)):
        sheet = dataclasses.replace(
            loaded.sheet, mine=crowd("Mine", roster), free_agents=crowd("Free", 40)
        )
        server._seasons[chat.world.league.id] = (
            time.monotonic(), dataclasses.replace(loaded, sheet=sheet),
        )  # fmt: skip
        raw = server.get_rest_of_season(None)
        out = json.loads(raw)
        assert len(raw) <= MAX_RESULT_CHARS
        assert len(out["my_players"]) == roster
        assert out["my_players"][-1]["name"].endswith(f" {roster - 1}")  # the one to drop
        assert 5 <= len(out["free_agents"]) <= 12
        assert out["free_agents_judged"] == 40
        assert all(("by_category" in p) is split for p in out["my_players"] + out["free_agents"])


def test_a_score_that_can_still_be_locked_is_shown_beside_the_drop_flag(chat: Chat) -> None:
    b = chat.ids["Player B"]

    def lockable(session: Session, league: League, now: datetime) -> WeeklySheet:
        ws = load_weekly(session, league, now=now)
        mine = tuple(
            dataclasses.replace(p, lockable_points=50.0) if p.player_id == b else p
            for p in ws.mine.players
        )
        return dataclasses.replace(ws, mine=dataclasses.replace(ws.mine, players=mine))

    server = ToolServer(chat.engine, chat.server().scope, now=lambda: NOW, load_week=lockable)
    rows = {p["name"]: p for p in json.loads(server.get_rest_of_season(None))["my_players"]}
    assert rows["Player B"]["engine_may_drop"]
    assert rows["Player B"]["score_he_could_lock_now"] == 50.0
    assert "score_he_could_lock_now" not in rows["Player A"]


def test_the_outlook_and_the_ranking_agree_on_a_projected_player(chat: Chat) -> None:
    (look,) = chat.look("Player I")["players"]
    ranked = {p["name"]: p for p in chat.season()["free_agents"]}
    assert look["expected_from_here_on"]["fantasy_points"] == ranked["Player I"]["expected_a_game"]
    assert look["average_so_far"]["fantasy_points"] == ranked["Player I"]["average_so_far"]


def test_a_season_too_young_to_judge_is_refused_with_the_reason(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(season_facts, "FIRST_DAYS", 21)
    with pytest.raises(ToolError, match="21 days into the season"):
        chat.season()


# --------------------------------------------------------------------------------------- both


def test_both_only_read_and_the_ranking_is_kept(chat: Chat) -> None:
    server = chat.server()
    asks: tuple[Callable[[], str], ...] = (
        lambda: server.get_player_outlook([str(chat.ids["Player I"])], None),
        lambda: server.get_rest_of_season(None),
    )
    for ask in asks:
        with statements(chat.engine) as sent:
            ask()
        assert sent[0] == "SET TRANSACTION READ ONLY"
        assert all(s.lstrip().upper().startswith(("SELECT", "WITH")) for s in sent[1:]), sent
    with statements(chat.engine) as again:
        server.get_rest_of_season(None)
    assert again == []


def test_neither_shows_my_takes(chat: Chat) -> None:
    """The chat makes its own call before it hears mine (ADR 0068), so no tool may read them."""
    server = chat.server()
    with statements(chat.engine) as sent:
        server.get_player_outlook([str(chat.ids["Player I"])], None)
        server.get_rest_of_season(None)
    assert not [s for s in sent if TakeRow.__tablename__ in s]
