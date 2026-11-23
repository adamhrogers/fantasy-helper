"""Locks the user records in the app (ADR 0034): the table, and how the daily run reads them."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.sleeper import mapper as sleeper
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.recommendations import lock_or_pass_key
from fantasy_helper.domain.reports import CardKind
from fantasy_helper.domain.users import User
from fantasy_helper.pipeline.daily import run_daily
from fantasy_helper.registry.calls import log_call
from fantasy_helper.storage.repositories import game_locks, league_data, leagues
from fantasy_helper.storage.tables import GameLockRow, NbaGameRow, PlayerRow, RecommendationRow
from tests.contract.conftest import recorded
from tests.integration.test_daily import call
from tests.integration.test_ingest import (
    KEY,
    NOW,
    FixedClock,
    count,
    seed_snapshots,
    serve_fixtures,
    setup_owner,
)

pytestmark = pytest.mark.db

TIP = NOW + timedelta(hours=8)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


@pytest.fixture
def session(engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def sleeper_league(session: Session, owner: User) -> League:
    (league,) = [
        lg for lg in leagues.list_for_user(session, owner.id) if lg.platform.value == "sleeper"
    ]
    league_data.save_rules(
        session, league.id, sleeper.map_rules(recorded("sleeper_points/league.json")), NOW
    )
    return league


def player_and_game(session: Session, *, season: int = 2027) -> tuple[UUID, UUID]:
    player = PlayerRow(id=uuid4(), full_name="A Player", nba_team="DEN", positions=["PG"])
    game = NbaGameRow(
        id=uuid4(), season=season, espn_game_id=uuid4().hex, scoring_period=10, tip_utc=NOW,
        home_team="DEN", away_team="BOS",
    )  # fmt: skip
    session.add_all([player, game])
    session.flush()
    return player.id, game.id


def test_a_lock_is_kept_once_and_linked_to_the_call_it_answers(session: Session) -> None:
    owner = setup_owner(session)
    league = sleeper_league(session, owner)
    player, game = player_and_game(session)
    rec, _ = log_call(session, call(league.id, owner.id), lock_or_pass_key(player, game), now=NOW)

    first = game_locks.lock(session, owner.id, league, player, game, at=NOW)
    again = game_locks.lock(session, owner.id, league, player, game, at=NOW + timedelta(hours=3))
    assert again == first  # a second tap keeps the first time
    assert count(session, GameLockRow.id) == 1
    row = session.scalars(select(GameLockRow)).one()
    assert row.recommendation_id == rec.id  # the tap and the call it answers can be joined later
    assert count(session, RecommendationRow.id) == 1  # and the call itself was never touched

    assert game_locks.unlock(session, owner.id, league.id, player, game) == 1
    assert game_locks.unlock(session, owner.id, league.id, player, game) == 0  # nothing to undo
    assert count(session, GameLockRow.id) == 0
    assert count(session, RecommendationRow.id) == 1  # undoing a tap never edits the registry


def test_a_lock_with_no_logged_call_is_still_kept(session: Session) -> None:
    owner = setup_owner(session)
    league = sleeper_league(session, owner)
    player, game = player_and_game(session)
    game_locks.lock(session, owner.id, league, player, game, at=NOW)
    assert session.scalars(select(GameLockRow.recommendation_id)).one() is None


def test_a_lock_needs_a_real_player_and_a_game_of_the_leagues_season(session: Session) -> None:
    owner = setup_owner(session)
    league = sleeper_league(session, owner)
    player, game = player_and_game(session)
    _, last_season = player_and_game(session, season=2026)
    with pytest.raises(game_locks.UnknownGameOrPlayerError):
        game_locks.lock(session, owner.id, league, uuid4(), game, at=NOW)
    with pytest.raises(game_locks.UnknownGameOrPlayerError):
        game_locks.lock(session, owner.id, league, player, uuid4(), at=NOW)
    with pytest.raises(game_locks.UnknownGameOrPlayerError):
        game_locks.lock(session, owner.id, league, player, last_season, at=NOW)
    assert count(session, GameLockRow.id) == 0


def test_nobody_can_lock_in_or_undo_in_a_league_that_isnt_theirs(session: Session) -> None:
    owner = setup_owner(session)
    league = sleeper_league(session, owner)
    player, game = player_and_game(session)
    stranger = uuid4()
    with pytest.raises(game_locks.UnknownGameOrPlayerError):
        game_locks.lock(session, stranger, league, player, game, at=NOW)
    game_locks.lock(session, owner.id, league, player, game, at=NOW)
    assert game_locks.unlock(session, stranger, league.id, player, game) == 0
    assert count(session, GameLockRow.id) == 1


def test_reads_are_by_user_and_by_league_and_oldest_first(session: Session) -> None:
    owner = setup_owner(session)
    league = sleeper_league(session, owner)
    p1, g1 = player_and_game(session)
    p2, g2 = player_and_game(session)
    game_locks.lock(session, owner.id, league, p2, g2, at=NOW)
    game_locks.lock(session, owner.id, league, p1, g1, at=NOW - timedelta(days=1))
    week_ago = NOW - timedelta(days=7)
    assert [lock.player_id for lock in game_locks.recent_for_user(session, owner.id, week_ago)] == [
        p1,
        p2,
    ]
    assert [
        lock.player_id for lock in game_locks.for_league_since(session, league.id, week_ago)
    ] == [p1, p2]
    assert game_locks.recent_for_user(session, owner.id, NOW + timedelta(hours=1)) == []
    assert game_locks.recent_for_user(session, uuid4(), week_ago) == []
    assert game_locks.for_league_since(session, uuid4(), week_ago) == []


def test_the_daily_run_stops_asking_about_a_player_the_user_locked(
    session: Session, tmp_path: Path
) -> None:
    owner = setup_owner(session)
    for lg in leagues.list_for_user(session, owner.id):
        team = "1" if lg.platform is Platform.SLEEPER else "13"
        leagues.upsert(session, lg.model_copy(update={"my_team_external_id": team}))
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))

    def run() -> list:  # type: ignore[type-arg]
        result = run_daily(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
        (daily,) = [lg for lg in result.leagues if lg.lock_in]
        assert daily.report is not None
        return [daily.calls, daily.report.cards]

    calls, cards = run()
    lock_cards = [c for c in cards if c.kind is CardKind.LOCK_OR_PASS]
    assert len(lock_cards) == calls > 1
    target = lock_cards[0]
    player_id, game_id = UUID(str(target.data["player_id"])), UUID(str(target.data["game_id"]))
    name = target.title.removeprefix("Lock ").removeprefix("Pass on ").split(":")[0].split("'s ")[0]
    logged = count(session, RecommendationRow.id)

    # He didn't tap anything: the same cards come back (not tapping is the pass).
    assert run()[0] == calls

    (sleeper_league_row,) = [
        lg for lg in leagues.list_for_user(session, owner.id) if lg.platform.value == "sleeper"
    ]
    game_locks.lock(session, owner.id, sleeper_league_row, player_id, game_id, at=NOW)
    calls_after, cards_after = run()
    assert calls_after == calls - 1
    assert target.id not in {c.id for c in cards_after}  # no card for the player he locked
    recap = next(c for c in cards_after if c.id == "lock-in-recap")
    assert any(item.startswith(f"{name}: locked at ") for item in recap.items), recap.items
    assert (
        count(session, RecommendationRow.id) == logged
    )  # the call he locked on stays in the registry

    # Undo the tap and he is asked again: it is only what the user told the app.
    game_locks.unlock(session, owner.id, sleeper_league_row.id, player_id, game_id)
    assert run()[0] == calls


def test_a_lock_for_a_game_that_isnt_one_of_his_this_week_changes_nothing(
    session: Session, tmp_path: Path
) -> None:
    owner = setup_owner(session)
    for lg in leagues.list_for_user(session, owner.id):
        team = "1" if lg.platform is Platform.SLEEPER else "13"
        leagues.upsert(session, lg.model_copy(update={"my_team_external_id": team}))
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
    first = run_daily(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
    (daily,) = [lg for lg in first.leagues if lg.lock_in]
    assert daily.report is not None
    card = next(c for c in daily.report.cards if c.kind is CardKind.LOCK_OR_PASS)
    (league,) = [
        lg for lg in leagues.list_for_user(session, owner.id) if lg.platform.value == "sleeper"
    ]
    # A tap long ago for some other game: only a game of his own this week settles his week.
    old = player_and_game(session)[1]
    row = GameLockRow(
        id=uuid4(), user_id=owner.id, league_id=league.id,
        player_id=UUID(str(card.data["player_id"])), game_id=old,
        locked_at=datetime(2026, 10, 1, tzinfo=UTC),
    )  # fmt: skip
    session.add(row)
    session.flush()
    again = run_daily(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
    (daily_again,) = [lg for lg in again.leagues if lg.lock_in]
    assert daily_again.calls == daily.calls
