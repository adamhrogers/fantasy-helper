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
from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.recommendations import lock_or_pass_key
from fantasy_helper.domain.records import PlayerKey
from fantasy_helper.domain.reports import CardKind
from fantasy_helper.domain.users import User
from fantasy_helper.facts.lock_in import load_lock_in
from fantasy_helper.facts.weekly import WeekPlayer, load_weekly
from fantasy_helper.pipeline.daily import open_decisions, run_daily
from fantasy_helper.registry.calls import log_call
from fantasy_helper.storage.repositories import game_locks, league_data, leagues, players
from fantasy_helper.storage.tables import (
    GameLockRow,
    NbaGameRow,
    PlayerGameStatRow,
    PlayerRow,
    RecommendationRow,
)
from tests.contract.conftest import recorded
from tests.integration.test_daily import call
from tests.integration.test_daily_recap import MON, TUE, build_world
from tests.integration.test_daily_recap import NOW as RECAP_NOW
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


def test_a_repeated_tap_keeps_the_first_time_and_the_call_it_answered(session: Session) -> None:
    owner = setup_owner(session)
    league = sleeper_league(session, owner)
    player, game = player_and_game(session)
    rec, _ = log_call(session, call(league.id, owner.id), lock_or_pass_key(player, game), now=NOW)
    game_locks.lock(session, owner.id, league, player, game, at=NOW)
    # A later tap changes nothing: not the time, not the call it answered.
    later = game_locks.lock(session, owner.id, league, player, game, at=NOW + timedelta(hours=5))
    assert later.locked_at == NOW
    row = session.scalars(select(GameLockRow)).one()
    assert (row.locked_at, row.recommendation_id) == (NOW, rec.id)
    # After an undo, the next tap is a new lock with its own time.
    game_locks.unlock(session, owner.id, league.id, player, game)
    fresh = game_locks.lock(session, owner.id, league, player, game, at=NOW + timedelta(hours=9))
    assert fresh.locked_at == NOW + timedelta(hours=9)


def test_merging_a_duplicate_player_moves_his_locks_to_the_real_one(session: Session) -> None:
    owner = setup_owner(session)
    league = sleeper_league(session, owner)
    real, only_his = player_and_game(session)
    provisional, his_first = player_and_game(session)
    _, real_first = player_and_game(session)
    later = NOW + timedelta(hours=1)
    game_locks.lock(session, owner.id, league, provisional, only_his, at=NOW)
    game_locks.lock(session, owner.id, league, provisional, his_first, at=NOW)
    game_locks.lock(session, owner.id, league, real, his_first, at=later)
    game_locks.lock(session, owner.id, league, real, real_first, at=NOW)
    game_locks.lock(session, owner.id, league, provisional, real_first, at=later)
    _, tied = player_and_game(session)
    game_locks.lock(session, owner.id, league, provisional, tied, at=NOW)
    game_locks.lock(session, owner.id, league, real, tied, at=NOW)
    reals_tie = session.scalar(
        select(GameLockRow.id).where(GameLockRow.player_id == real, GameLockRow.game_id == tied)
    )

    key = PlayerKey(source=IdSource.SLEEPER, external_id="1")
    players.merge(session, provisional, real, key=key, method="override")  # no FK error

    rows = session.execute(
        select(GameLockRow.player_id, GameLockRow.game_id, GameLockRow.locked_at)
    ).all()
    # Every tap now belongs to the real player, and a game both were locked on keeps the first tap.
    assert sorted(map(tuple, rows)) == sorted(
        (real, game, NOW) for game in (only_his, his_first, real_first, tied)
    )
    # Two taps at the same moment keep the real player's.
    assert session.scalar(select(GameLockRow.id).where(GameLockRow.game_id == tied)) == reals_tie
    assert session.scalars(select(PlayerRow.id).where(PlayerRow.id == provisional)).all() == []


def test_a_tap_for_an_earlier_weeks_game_made_this_week_changes_nothing(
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
    pid = UUID(str(card.data["player_id"]))
    (league,) = [
        lg for lg in leagues.list_for_user(session, owner.id) if lg.platform.value == "sleeper"
    ]
    # A game of his own, but from last week, tapped this week: it must still be refused because
    # it is not one of this week's games (the tap is recent, so only game matching can drop it).
    last_week = NOW - timedelta(days=9)
    old_game = NbaGameRow(
        id=uuid4(), season=league.season, espn_game_id=uuid4().hex, scoring_period=1,
        tip_utc=last_week, home_team="DEN", away_team="BOS",
    )  # fmt: skip
    session.add(old_game)
    session.add(PlayerGameStatRow(
        player_id=pid, game_id=old_game.id, season=league.season,
        game_date=last_week.date(), scoring_period=1, team="DEN", played=True, pts=50.0,
    ))  # fmt: skip
    session.flush()
    game_locks.lock(session, owner.id, league, pid, old_game.id, at=NOW - timedelta(hours=1))
    again = run_daily(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
    (daily_again,) = [lg for lg in again.leagues if lg.lock_in]
    assert daily_again.calls == daily.calls


def test_daily_and_weekly_use_the_same_locked_game_when_taps_come_out_of_order(
    session: Session,
) -> None:
    """Two taps for one player: the later game was tapped first, so it wins (ADR 0034). Also
    tapped, even earlier: a game he wasn't in (another game the same day). Both reports read the
    saved locks and the box scores, and must land on the same game and the same score."""
    world = build_world(session, lock_in=True)
    a = world.players["A"]
    user_id = world.league.user_id
    stranger_game = NbaGameRow(
        id=uuid4(), season=2027, espn_game_id=uuid4().hex, scoring_period=1,
        tip_utc=datetime(2026, 11, 3, 0, 30, tzinfo=UTC), home_team="LAL", away_team="DEN",
    )  # fmt: skip
    session.add(stranger_game)
    session.flush()
    base = RECAP_NOW - timedelta(days=2)
    for step, game in enumerate((stranger_game.id, world.game_ids[TUE], world.game_ids[MON])):
        game_locks.lock(session, user_id, world.league, a, game, at=base + timedelta(hours=step))

    starters = load_lock_in(session, world.league, now=RECAP_NOW).starters
    daily = next(s for s in starters if s.player_id == a).locked
    weekly = next(
        p for p in load_weekly(session, world.league, now=RECAP_NOW).mine.active
        if p.player_id == a
    )  # fmt: skip
    assert daily is not None
    assert daily.game_id == world.game_ids[TUE]  # the first tap that qualifies, not the earliest
    assert daily.points == pytest.approx(38.0)
    assert weekly.locked_points == pytest.approx(daily.points)


def test_a_tap_on_the_opponents_card_tells_the_app_which_game_counts(
    session: Session, tmp_path: Path
) -> None:
    """ADR 0037: the opponent's starters who have played get one tap per game. A tap is kept in
    the same table as my own locks, and the next run counts that starter as told."""
    owner = setup_owner(session)
    for lg in leagues.list_for_user(session, owner.id):
        team = "1" if lg.platform is Platform.SLEEPER else "13"
        leagues.upsert(session, lg.model_copy(update={"my_team_external_id": team}))
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))

    def opponent_card() -> dict:  # type: ignore[type-arg]
        result = run_daily(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
        (daily,) = [lg for lg in result.leagues if lg.lock_in]
        assert daily.report is not None
        (card,) = [c for c in daily.report.cards if c.kind is CardKind.OPPONENT_LOCKS]
        assert card.data is not None
        return dict(card.data)

    before = opponent_card()
    untold = before["untold"]
    assert untold >= 1
    assert before["matchup"]["their_untold"] == untold  # the chance counts the same starters
    assert before["matchup"]["win_probability"] is not None
    target = next(p for p in before["players"] if p["locked_game_id"] is None)
    player_id, game_id = UUID(target["player_id"]), UUID(target["games"][0]["game_id"])

    (league,) = [
        lg for lg in leagues.list_for_user(session, owner.id) if lg.platform is Platform.SLEEPER
    ]
    game_locks.lock(session, owner.id, league, player_id, game_id, at=NOW)
    after = opponent_card()
    assert after["untold"] == untold - 1
    assert after["matchup"]["their_untold"] == untold - 1
    (tapped,) = [p for p in after["players"] if p["player_id"] == target["player_id"]]
    assert tapped["locked_game_id"] == str(game_id)

    game_locks.unlock(session, owner.id, league.id, player_id, game_id)
    assert opponent_card()["untold"] == untold  # untapped, he's unknown again


def test_the_week_loader_dates_each_played_game_and_the_locked_one(session: Session) -> None:
    """Stage 2 of lock-in v2: `played_days` lines up with `played_points`, and `locked_day` is
    the day of the game `first_locked_game` picked (the first tap that qualifies), not the day of
    the earliest tap or of a game he wasn't in. No lock, no day."""
    world = build_world(session, lock_in=True)
    a, d = world.players["A"], world.players["D"]
    user_id = world.league.user_id

    def players() -> dict[UUID, WeekPlayer]:
        return {
            p.player_id: p
            for p in (
                *load_weekly(session, world.league, now=RECAP_NOW).mine.active,
                *load_weekly(session, world.league, now=RECAP_NOW).opponent.active,  # type: ignore[union-attr]
            )
        }

    before = players()[a]
    assert before.locked_points is None
    assert before.locked_day is None
    assert len(before.played_days) == len(before.played_points) == 3
    assert before.played_days == (MON, TUE, MON + timedelta(days=2))

    stranger_game = NbaGameRow(
        id=uuid4(), season=2027, espn_game_id=uuid4().hex, scoring_period=1,
        tip_utc=datetime(2026, 11, 3, 0, 30, tzinfo=UTC), home_team="LAL", away_team="DEN",
    )  # fmt: skip
    session.add(stranger_game)
    session.flush()
    base = RECAP_NOW - timedelta(days=2)
    for step, game in enumerate((stranger_game.id, world.game_ids[TUE], world.game_ids[MON])):
        game_locks.lock(session, user_id, world.league, a, game, at=base + timedelta(hours=step))
    got = players()
    assert got[a].locked_day == TUE
    assert got[a].locked_points == pytest.approx(38.0)
    assert got[d].locked_day is None
    assert len(got[d].played_days) == len(got[d].played_points)


def test_a_late_tap_on_an_earlier_game_settles_a_player_who_has_played_again(
    session: Session,
) -> None:
    """The user locked Monday's game on the platform and only says so after playing again (ADR 0034,
    2026-12-25 update): Monday's score counts, and there is nothing left to decide for him."""
    world = build_world(session, lock_in=True)
    a = world.players["A"]
    session.add(NbaGameRow(  # a game still to come, so there is something to decide
        id=uuid4(), season=2027, espn_game_id=uuid4().hex, scoring_period=5,
        tip_utc=datetime(2026, 11, 7, 0, 30, tzinfo=UTC), home_team="BOS", away_team="NYK",
    ))  # fmt: skip
    session.flush()
    before = load_lock_in(session, world.league, now=RECAP_NOW).starters
    asked = next(s for s in open_decisions(before) if s.player_id == a)  # about a later game
    assert asked.latest is not None
    assert asked.latest.game_id != world.game_ids[MON]
    game_locks.lock(
        session, world.league.user_id, world.league, a, world.game_ids[MON],
        at=RECAP_NOW - timedelta(minutes=5),
    )  # fmt: skip
    starters = load_lock_in(session, world.league, now=RECAP_NOW).starters
    locked = next(s for s in starters if s.player_id == a).locked
    assert locked is not None
    assert locked.game_id == world.game_ids[MON]
    assert a not in {s.player_id for s in open_decisions(starters)}
