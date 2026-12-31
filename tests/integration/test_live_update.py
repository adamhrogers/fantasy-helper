"""Working a league's numbers out again during the day (ADR 0074), against Postgres. The morning is
test_daily_recap's: 6:20 AM on Thursday 2026-11-05, with games that night and on Friday."""

import dataclasses
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import LineupMode
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.records import RosterEntryRecord
from fantasy_helper.domain.reports import ReportDocument, ReportKind
from fantasy_helper.domain.screens import (
    DayStatus,
    LeagueScreen,
    LiveKind,
    MoveSource,
    ScreenMove,
    ScreenPlayer,
)
from fantasy_helper.evaluation.grader import grade_calls
from fantasy_helper.facts.availability import NO_NEWS, GameNews
from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.pipeline import live_update
from fantasy_helper.pipeline.box_cache import season_box_scores
from fantasy_helper.pipeline.live_update import LeagueHeldError, Now, can_update, update_league
from fantasy_helper.storage.raw_store import LocalRawStore
from fantasy_helper.storage.repositories import league_data, nba
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import PlayerExternalIdRow, RecommendationRow
from tests.integration.test_daily_recap import CATEGORY_RULES, NOW, World, build_world, key
from tests.integration.test_daily_sheets import owner_of, run_league
from tests.integration.test_day_to_day import report as list_player_a
from tests.integration.test_stream_calls import streaming_world
from tests.integration.test_weekly_chart import FRI, THU, add_thursday_and_friday

pytestmark = pytest.mark.db

LATER = NOW + timedelta(hours=9, minutes=41)  # 4:01 PM Eastern, before Thursday's game
OUT, MAYBE, PLAYS = InjuryStatus.OUT, InjuryStatus.DAY_TO_DAY, InjuryStatus.ACTIVE


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def morning(session: Session, world: World) -> LeagueScreen:
    out = run_league(session, world.league, NOW)
    assert out.failure is None
    return screen_of(session, world)


def saved(session: Session, world: World) -> ReportDocument:
    session.expire_all()
    (report,) = saved_reports.for_user(session, world.league.user_id, ReportKind.DAILY)
    return report


def screen_of(session: Session, world: World) -> LeagueScreen:
    screen = saved(session, world).screen
    assert screen is not None
    return screen


def news(world: World, **listed: dict[date, InjuryStatus]) -> GameNews:
    return GameNews({world.players[name]: games for name, games in listed.items()})


def check(
    session: Session,
    world: World,
    heard: GameNews = NO_NEWS,
    roster: list[tuple[RosterEntryRecord, UUID]] | None = None,
    minutes: int = 0,
    adds: list[str] | None = None,
    last_seen: datetime | None = None,
) -> bool:
    now = Now(
        LATER + timedelta(minutes=minutes), heard, lambda season: nba.box_scores(session, season)
    )
    report = saved(session, world)
    assert can_update(session, world.league, report, now.at)
    return update_league(
        session,
        world.league,
        owner_of(session, world.league),
        report,
        roster,
        now,
        load_adds=lambda: (adds if adds is not None else []).append("asked"),
        last_seen=last_seen,
    )


def roster_with(
    session: Session, world: World, **moved: tuple[str, str] | None
) -> list[tuple[RosterEntryRecord, UUID]]:
    """The stored rosters after some moves: a player's new (team, slot), or None when dropped."""
    names = {pid: name for name, pid in world.players.items()}
    now = {
        names[pid]: (team, slot)
        for team, pid, slot in league_data.latest_rosters(session, world.league.id)
    }
    spots = {name: spot for name, spot in (now | moved).items() if spot is not None}
    return [
        (RosterEntryRecord(team_external_id=team, player=key(n), slot=slot), world.players[n])
        for n, (team, slot) in spots.items()
    ]


def said(screen: LeagueScreen) -> list[tuple[str, LiveKind, bool | None]]:
    assert screen.live is not None
    return [(c.name, c.kind, c.mine) for c in screen.live.changes]


def calls(session: Session) -> dict[str, str]:
    rows = session.execute(select(RecommendationRow.dedupe_key, RecommendationRow.producer))
    return {dedupe: producer["agent_setup"] for dedupe, producer in rows}


# --------------------------------------------------------------------------- news about a player


def test_nothing_is_worked_out_when_nothing_changed(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = streaming_world(session)
    before = morning(session, world)
    monkeypatch.setattr(live_update, "load_weekly", None)  # would break if it were called
    same = roster_with(session, world)
    assert not check(session, world, news(world, A={THU: PLAYS}), same)
    assert screen_of(session, world) == before


def test_a_starter_ruled_out_tonight_lowers_the_projection_at_once(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    before = morning(session, world)
    first = saved(session, world)
    logged = calls(session)
    assert check(session, world, news(world, A={THU: OUT}))

    after = screen_of(session, world)
    assert before.matchup is not None
    assert after.matchup is not None
    assert before.matchup.my_points == pytest.approx(150 + 74, abs=0.06)
    # Tonight counts nothing, and Friday is the usual 60% for his first games out (ADR 0065).
    assert after.matchup.my_points == pytest.approx(150 + 37 * 0.60, abs=0.06)
    assert after.matchup.their_points == before.matchup.their_points
    assert after.matchup.win_probability is not None
    assert before.matchup.win_probability is not None
    assert after.matchup.win_probability < before.matchup.win_probability
    assert said(after) == [("Player A", LiveKind.OUT, True)]
    assert after.live is not None
    assert after.live.at == LATER
    assert after.live.ruled_out == {world.players["A"]: (THU,)}
    assert after.listed[world.players["A"]] is OUT
    days = {p.name: {d.day: d.status for d in p.days} for p in after.roster}["Player A"]
    assert days == {THU: DayStatus.OUT, FRI: DayStatus.STARTS}

    # The rest is the morning's, and so is the chance to win that gets graded (ADR 0054).
    second = saved(session, world)
    assert (second.id, second.generated_at, second.cards) == (
        first.id,
        first.generated_at,
        first.cards,
    )
    assert (after.night, after.odds_call_id) == (before.night, before.odds_call_id)
    assert calls(session) == logged
    # What a recalculation starts from is the new week (ADR 0064).
    assert second.id is not None
    week = saved_reports.saved_week(session, world.league.user_id, second.id)
    assert week is not None
    assert week.week is not None
    mine = {p["name"]: p for p in week.week["mine"]["players"]}
    assert [g["play_probability"] for _, g in mine["Player A"]["week"]["games"]] == [0.0, 0.60]

    # The next check hears the same, and does nothing.
    assert not check(session, world, news(world, A={THU: OUT}), minutes=15)
    assert screen_of(session, world) == after


def test_a_player_cleared_to_play_counts_in_full_again(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    list_player_a(session, world, "day_to_day")
    before = morning(session, world)
    assert before.matchup is not None
    assert before.matchup.my_points == pytest.approx(150 + 74 * 0.76, abs=0.06)
    assert check(session, world, news(world, A={THU: PLAYS}))
    after = screen_of(session, world)
    assert after.matchup is not None
    assert after.matchup.my_points == pytest.approx(150 + 74, abs=0.06)
    assert said(after) == [("Player A", LiveKind.ACTIVE, True)]
    # Then he's a late scratch: the newer news replaces the older line.
    assert check(session, world, news(world, A={THU: OUT}), minutes=120)
    assert said(screen_of(session, world)) == [("Player A", LiveKind.OUT, True)]


def test_a_player_already_listed_out_is_ruled_out_of_tonights_game(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    list_player_a(session, world, "out")
    before = morning(session, world)
    assert before.matchup is not None
    assert before.matchup.my_points == pytest.approx(150 + 74 * 0.60, abs=0.06)
    assert check(session, world, news(world, A={THU: OUT}))
    after = screen_of(session, world)
    assert after.matchup is not None
    assert after.matchup.my_points == pytest.approx(150 + 37 * 0.60, abs=0.06)
    assert said(after) == [("Player A", LiveKind.RULED_OUT, True)]


def test_a_report_that_changes_no_number_says_nothing(session: Session) -> None:
    """B has no projection for tonight, so nothing counted on him."""
    world = build_world(session)
    add_thursday_and_friday(session, world)
    morning(session, world)
    heard = news(world, B={THU: OUT})
    assert check(session, world, heard)  # his first listing is news in itself
    twice = screen_of(session, world)
    both = news(world, B={THU: OUT, FRI: OUT})
    assert not check(session, world, both, minutes=15)
    after = screen_of(session, world)
    assert twice.live is not None
    assert after.live is not None
    assert (after.live.at, after.live.changes) == (twice.live.at, twice.live.changes)
    assert after.live.ruled_out == {world.players["B"]: (THU, FRI)}
    assert not check(session, world, both, minutes=30)


def test_a_player_on_another_team_only_changes_his_label(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    before = morning(session, world)
    monkeypatch.setattr(live_update, "load_weekly", None)
    assert not check(session, world, news(world, G={THU: MAYBE}))
    after = screen_of(session, world)
    assert after.listed == before.listed | {world.players["G"]: MAYBE}
    assert after.live is None
    assert after.matchup == before.matchup


def test_a_categories_league_updates_its_games_and_labels(session: Session) -> None:
    world = build_world(session, scoring=CATEGORY_RULES)
    add_thursday_and_friday(session, world)
    before = morning(session, world)
    assert before.games_left is not None
    assert check(session, world, news(world, A={THU: OUT}))
    after = screen_of(session, world)
    assert after.games_left is not None
    assert after.games_left.mine == before.games_left.mine - 1
    assert after.categories == before.categories
    assert not after.can_recalculate


# --------------------------------------------------------------------------- suggestions


def test_a_suggested_player_ruled_out_is_replaced_and_the_new_call_graded_apart(
    session: Session,
) -> None:
    world = streaming_world(session)
    before = morning(session, world)
    first = calls(session)
    assert "Player I" in {m.add.name for m in before.moves}
    assert check(session, world, news(world, I={THU: OUT, FRI: OUT}))
    after = screen_of(session, world)
    assert after.moves
    assert "Player I" not in {m.add.name for m in after.moves}
    assert said(after) == [("Player I", LiveKind.OUT, None)]

    # The morning's calls are as they were. One it had already made is shown as logged then, and
    # only a new one is logged, under its own name.
    now = calls(session)
    assert first.items() <= now.items()
    new = {k: v for k, v in now.items() if k not in first}
    shown = {m.recommendation_id for m in after.moves}
    assert {m.recommendation_id for m in before.moves} | {i for i in shown} <= set(
        session.scalars(select(RecommendationRow.id))
    )
    assert set(new.values()) <= {"live"}
    assert all(k.startswith(f"ai:live:{THU}:") for k in new)
    # Graded with the morning's calls: exactly the morning's.
    grades = grade_calls(session, world.league.user_id, LATER)
    assert {g.call.key for g in grades.grades} <= set(first)
    live = grade_calls(session, world.league.user_id, LATER, agent_setup="live")
    assert {g.call.key for g in live.grades} == {k for k in new if ":stream:" in k}


def test_my_pickup_counts_and_the_adds_left_are_read_again(session: Session) -> None:
    world = streaming_world(session)
    before = morning(session, world)
    picked = next(m for m in before.moves if m.add.name == "Player I")
    dropped = picked.drop.name.removeprefix("Player ")
    asked: list[str] = []
    roster = roster_with(session, world, I=("1", "UTIL"), **{dropped: None})
    assert check(session, world, roster=roster, adds=asked)
    after = screen_of(session, world)
    assert asked == ["asked"]
    assert set(said(after)) == {
        ("Player I", LiveKind.ADDED, True),
        (picked.drop.name, LiveKind.DROPPED, True),
    }
    assert before.matchup is not None
    assert after.matchup is not None
    assert after.matchup.my_points > before.matchup.my_points + 10
    assert "Player I" in {p.name for p in after.roster}
    assert picked.add.player_id not in {m.add.player_id for m in after.moves}


def test_a_suggested_player_taken_by_someone_else_is_no_longer_suggested(session: Session) -> None:
    world = streaming_world(session)
    morning(session, world)
    assert check(session, world, roster=roster_with(session, world, I=("3", "BENCH")))
    after = screen_of(session, world)
    assert said(after) == [("Player I", LiveKind.ADDED, None)]
    assert "Player I" not in {m.add.name for m in after.moves}


def test_other_teams_benches_dont_matter_in_a_daily_league(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    morning(session, world)
    monkeypatch.setattr(live_update, "load_weekly", None)
    roster = roster_with(session, world, D=("2", "BENCH"), G=("3", "BENCH"))
    assert not check(session, world, roster=roster)
    stored = {pid: slot for _, pid, slot in league_data.latest_rosters(session, world.league.id)}
    assert stored[world.players["D"]] == stored[world.players["G"]] == "BENCH"  # saved all the same


def test_claudes_words_stay_and_his_pick_goes_when_it_cant_be_made(session: Session) -> None:
    world = streaming_world(session)
    before = morning(session, world)
    report = saved(session, world)
    assert report.id is not None
    a = ScreenPlayer(player_id=world.players["I"], name="Player I")
    b = ScreenPlayer(player_id=world.players["B"], name="Player B")
    pick = ScreenMove(
        source=MoveSource.CLAUDE,
        recommendation_id=before.moves[0].recommendation_id,
        add=a,
        drop=b,
        gain=1.0,
        games_added=1,
        why="Because.",
    )
    written = before.model_copy(
        update={"moves": (pick, *before.moves), "summary": "Mine.", "recap": "Theirs."}
    )
    saved_reports.update_screen(session, report.id, written)
    assert check(session, world, news(world, A={THU: MAYBE}))
    after = screen_of(session, world)
    assert (after.summary, after.recap) == ("Mine.", "Theirs.")
    assert after.moves[0] == pick
    assert sum(m.add.player_id == a.player_id and m.drop.player_id == b.player_id
               for m in after.moves) == 1  # fmt: skip
    # B is dropped: the pick can't be made any more.
    assert check(session, world, roster=roster_with(session, world, B=None), minutes=15)
    assert pick not in screen_of(session, world).moves


# --------------------------------------------------------------------------- lock-in


def test_a_lock_call_turns_when_his_games_left_go(session: Session) -> None:
    world = build_world(session, lock_in=True)
    add_thursday_and_friday(session, world)
    # Someone whose waiting is worth more than his last game, as the morning sees it.
    before = morning(session, world)
    assert before.locks is not None
    advice = {s.name: s.advice for s in before.locks.mine}
    waits = [name for name, a in advice.items() if a is not None and not a.lock]
    first = calls(session)
    name = waits[0] if waits else "Player A"
    letter = name.removeprefix("Player ")
    assert check(session, world, news(world, **{letter: {THU: OUT, FRI: OUT}}))
    after = screen_of(session, world)
    assert after.locks is not None
    now = {s.name: s for s in after.locks.mine}[name]
    assert now.advice is not None
    assert now.advice.lock
    assert now.days_left == ()
    new = {k for k in calls(session) if k not in first}
    if waits:
        assert [k.rsplit(":", 3)[1] for k in new] == ["lock_or_pass"]


def test_a_starter_benched_in_a_lock_in_league_stops_counting(session: Session) -> None:
    world = build_world(session, lock_in=True)
    add_thursday_and_friday(session, world)
    before = morning(session, world)
    assert check(session, world, roster=roster_with(session, world, A=("1", "BENCH")))
    after = screen_of(session, world)
    assert said(after) == [("Player A", LiveKind.BENCHED, True)]
    assert before.locks is not None
    assert after.locks is not None
    assert "Player A" in {s.name for s in before.locks.mine}
    assert "Player A" not in {s.name for s in after.locks.mine}


def test_a_starter_benched_after_his_game_began_still_counts_today(session: Session) -> None:
    """Thursday's game starts at 7:30 PM Eastern (00:30 UTC). The 7:31 check still sees who
    started it; from 7:46 on a move is for tomorrow."""
    world = build_world(session, lock_in=True)
    add_thursday_and_friday(session, world)
    before = morning(session, world)
    benched = roster_with(session, world, A=("1", "BENCH"))
    assert not check(session, world, roster=benched, minutes=4 * 60)  # 8:01 PM
    assert screen_of(session, world) == before
    assert not check(session, world, roster=benched, minutes=4 * 60 + 15)


def test_a_player_added_after_his_game_began_doesnt_get_tonights_points(session: Session) -> None:
    world = streaming_world(session)
    before = morning(session, world)
    assert before.matchup is not None
    roster = roster_with(session, world, I=("1", "UTIL"))
    with session.begin_nested() as early:
        assert check(session, world, roster=roster)
        in_time = screen_of(session, world).matchup
        early.rollback()
    assert check(session, world, roster=roster, minutes=4 * 60)
    late = screen_of(session, world).matchup
    assert in_time is not None
    assert late is not None
    assert before.matchup.my_points < late.my_points < in_time.my_points
    # The next change, two checks later, still knows he joined late.
    assert check(session, world, news(world, A={FRI: MAYBE}), roster, minutes=4 * 60 + 30)
    after = screen_of(session, world).matchup
    assert after is not None
    assert after.my_points < late.my_points


def test_a_move_seen_first_after_the_start_counts_when_no_check_ran_at_it(
    session: Session,
) -> None:
    """The check at the start failed. 7:46 PM's is the first look since, so a starter benched may
    have been benched in time. Had 7:31's check seen him starting, he'd count today."""
    world = build_world(session, lock_in=True)
    add_thursday_and_friday(session, world)
    morning(session, world)
    benched = roster_with(session, world, A=("1", "BENCH"))
    tip, late = datetime(2026, 11, 6, 0, 30, tzinfo=UTC), 3 * 60 + 45
    seen = tip + timedelta(minutes=1)
    assert not check(session, world, roster=benched, minutes=late, last_seen=seen)
    seen = tip - timedelta(minutes=14)
    assert check(session, world, roster=benched, minutes=late, last_seen=seen)


def test_a_starter_dropped_after_his_game_began_still_counts_today(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    session.add(
        PlayerExternalIdRow(
            source="espn", external_id="A", player_id=world.players["A"], match_method="primary"
        )
    )
    before = morning(session, world)
    assert not check(session, world, roster=roster_with(session, world, A=None), minutes=4 * 60)
    assert screen_of(session, world) == before
    # Someone on the bench wasn't going to score: he's gone at once.
    assert check(session, world, roster=roster_with(session, world, C=None), minutes=4 * 60)
    assert said(screen_of(session, world)) == [("Player C", LiveKind.DROPPED, True)]


def test_a_move_another_run_stored_first_is_still_counted(session: Session) -> None:
    """The weekly run, or Adam's own `fh ingest`, stores the rosters and leaves the screen."""
    world = streaming_world(session)
    before = morning(session, world)
    roster = roster_with(session, world, I=("1", "UTIL"), C=None)
    league_data.replace_roster(session, world.league.id, THU, roster)
    assert check(session, world, roster=roster)
    after = screen_of(session, world)
    assert before.matchup is not None
    assert after.matchup is not None
    assert after.matchup.my_points > before.matchup.my_points + 10
    assert set(said(after)) == {
        ("Player I", LiveKind.ADDED, True),
        ("Player C", LiveKind.DROPPED, True),
    }
    assert not check(session, world, roster=roster, minutes=15)
    # Claude's words, saved with the screen from before the update, put it behind again.
    report = saved(session, world)
    assert report.id is not None
    saved_reports.update_screen(session, report.id, before)
    assert check(session, world, roster=roster, minutes=30)
    assert screen_of(session, world).matchup == after.matchup


def test_a_new_suggestion_who_is_listed_is_labeled_and_no_news_later(session: Session) -> None:
    """Suggested for the first time by the update itself, so nobody was watching him before it."""
    world = streaming_world(session)
    morning(session, world)
    heard = news(world, I={THU: OUT, FRI: OUT})
    with session.begin_nested() as trial:
        assert check(session, world, heard)
        (other, *_) = [m.add for m in screen_of(session, world).moves]
        trial.rollback()
    maybe = {other.player_id: {THU: MAYBE, FRI: MAYBE}}
    heard = GameNews({**heard.games, **maybe})
    assert check(session, world, heard)
    first = screen_of(session, world)
    assert other.player_id in {m.add.player_id for m in first.moves}
    assert first.listed[other.player_id] is MAYBE
    assert not check(session, world, heard, minutes=15)
    assert screen_of(session, world) == first


# --------------------------------------------------------------------------- when not to


def test_a_league_whose_data_fails_the_check_keeps_its_numbers(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fantasy_helper.domain.holds import Hold
    from fantasy_helper.pipeline.preflight import Preflight

    world = build_world(session)
    add_thursday_and_friday(session, world)
    before = morning(session, world)
    monkeypatch.setattr(
        live_update, "preflight", lambda *_a: Preflight(held=(Hold.PROJECTIONS_MISSING,))
    )
    with pytest.raises(LeagueHeldError), session.begin_nested():
        check(session, world, news(world, A={THU: OUT}))
    assert screen_of(session, world) == before


def test_only_todays_report_with_a_game_still_to_start_is_updated(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    morning(session, world)
    report = saved(session, world)
    assert can_update(session, world.league, report, LATER)
    assert not can_update(session, world.league, report, LATER + timedelta(days=1))
    friday = report.model_copy(update={"for_date": FRI})
    assert can_update(session, world.league, friday, LATER + timedelta(days=1))
    assert not can_update(session, world.league, friday, LATER + timedelta(days=1, hours=6))
    no_screen = report.model_copy(update={"screen": None})
    assert not can_update(session, world.league, no_screen, LATER)


# --------------------------------------------------------------------------- the box scores


def test_the_box_scores_are_read_from_the_copy_until_they_change(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    store = LocalRawStore(tmp_path)
    rows = season_box_scores(session, store, 2027, LATER)
    from_database = nba.box_scores
    monkeypatch.setattr(nba, "box_scores", None)
    copied = season_box_scores(session, store, 2027, LATER + timedelta(minutes=15))
    assert len(copied) == len(rows) == session.scalar(select(func.count()).select_from(
        type(rows[0]).__table__))  # fmt: skip
    monkeypatch.setattr(nba, "box_scores", from_database)
    assert load_weekly(session, world.league, now=LATER, box_scores=copied) == load_weekly(
        session, world.league, now=LATER, box_scores=rows
    )
    assert not set(copied) & set(session.new)

    rows[0].pts = 99.0
    rows[0].updated_at = datetime(2030, 1, 1, tzinfo=UTC)
    session.flush()
    fresh = season_box_scores(session, store, 2027, LATER + timedelta(minutes=30))
    assert 99.0 in {r.pts for r in fresh}


def test_the_lineup_mode_is_the_leagues_own(session: Session) -> None:
    world = build_world(session, lock_in=True)
    rules = league_data.latest_rules(session, world.league.id)
    assert rules is not None
    assert rules[1].lineup_mode is LineupMode.LOCK_IN
    assert dataclasses.is_dataclass(Now)
