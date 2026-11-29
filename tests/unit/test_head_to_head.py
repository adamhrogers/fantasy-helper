"""The head-to-head view (lock-in stage 2, ADR 0037): the pairing engine, the facts, the builder
and the card (no database). Made-up names only."""

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from fantasy_helper.adapters.sleeper import mapper as sleeper
from fantasy_helper.domain.facts import (
    FactHeadToHead,
    FactHeadToHeadPlayer,
    FactHeadToHeadRow,
    FactSheet,
    HeadToHeadStatus,
    SheetKind,
)
from fantasy_helper.domain.league import League, LineupMode, Platform
from fantasy_helper.domain.player import Position
from fantasy_helper.domain.reports import MAX_ITEM_LENGTH, MAX_ITEMS, CardKind, ReportKind
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.head_to_head import RankedInput, pair_by_rank, rank
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.facts.lock_in import GameScore, LockInSheet, OpponentStarter, OpponentWeek
from fantasy_helper.facts.weekly import TeamWeek, WeekPlayer
from fantasy_helper.pipeline.weekly import head_to_head, lock_in_value
from fantasy_helper.reports.daily import lock_in_cards
from fantasy_helper.reports.head_to_head import head_to_head_card, status_text
from fantasy_helper.reports.weekly import weekly_report
from tests.contract.conftest import recorded

MON, TUE, WED, SAT = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4), date(2026, 11, 7)
NOW = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)
RULES = sleeper.map_rules(recorded("sleeper_points/league.json")).rules


# ---- engine ----------------------------------------------------------------------------------


def ri(name: str, average: float | None, pid: int = 1) -> RankedInput:
    return RankedInput(UUID(int=pid), name, average)


def test_ranks_by_average_highest_first_and_pairs_best_against_best() -> None:
    mine = [ri("A", 30.0, 1), ri("B", 50.0, 2)]
    theirs = [ri("C", 40.0, 3), ri("D", 20.0, 4)]
    pairs = pair_by_rank(mine, theirs)
    assert [(a.name, b.name) for a, b in pairs if a and b] == [("B", "C"), ("A", "D")]


def test_ties_go_by_name_then_id() -> None:
    same = [ri("Zed", 30.0, 1), ri("Amy", 30.0, 9), ri("Amy", 30.0, 2)]
    assert [(p.name, p.player_id.int) for p in rank(same)] == [("Amy", 2), ("Amy", 9), ("Zed", 1)]


def test_no_average_ranks_last_by_name_then_id() -> None:
    players = [ri("Bo", None, 5), ri("Al", None, 6), ri("Cy", 1.0, 7)]
    assert [p.name for p in rank(players)] == ["Cy", "Al", "Bo"]


def test_order_of_the_input_changes_nothing() -> None:
    mine = [ri("A", 30.0, 1), ri("B", 30.0, 2), ri("C", None, 3), ri("D", 10.0, 4)]
    theirs = [ri("E", 30.0, 5), ri("F", None, 6)]
    forward = pair_by_rank(mine, theirs)
    assert pair_by_rank(list(reversed(mine)), list(reversed(theirs))) == forward


def test_the_longer_side_gets_rows_with_no_counterpart_either_way() -> None:
    a, b, c = ri("A", 3.0, 1), ri("B", 2.0, 2), ri("C", 1.0, 3)
    assert pair_by_rank([a, b, c], [a]) == [(a, a), (b, None), (c, None)]
    assert pair_by_rank([a], [a, b, c]) == [(a, a), (None, b), (None, c)]


def test_empty_lists() -> None:
    assert pair_by_rank([], []) == []
    assert pair_by_rank([], [ri("A", 1.0)]) == [(None, ri("A", 1.0))]


def test_ranking_uses_the_unrounded_average() -> None:
    # Rounded to a decimal both are 30.0, so the name would put "Abe" first: only the real
    # average puts "Zed" first.
    assert [p.name for p in rank([ri("Abe", 30.01, 1), ri("Zed", 30.04, 2)])] == ["Zed", "Abe"]


# ---- facts -----------------------------------------------------------------------------------


def fact_player(
    status: HeadToHeadStatus = HeadToHeadStatus.NOT_PLAYED,
    locked: float | None = None,
    **over: Any,
) -> FactHeadToHeadPlayer:
    args: dict[str, Any] = dict(
        player_id=uuid4(), name="Pat", slot="PG", status=status, locked_points=locked,
        games_left=1, expected=30.0, sd=5.0,
    )  # fmt: skip
    args.update(over)
    return FactHeadToHeadPlayer(**args)


def test_locked_exactly_when_there_is_a_locked_score() -> None:
    fact_player(HeadToHeadStatus.LOCKED, 40.0)
    with pytest.raises(ValidationError):
        fact_player(HeadToHeadStatus.LOCKED, None)
    with pytest.raises(ValidationError):
        fact_player(HeadToHeadStatus.NOT_PLAYED, 40.0)
    with pytest.raises(ValidationError):
        fact_player(HeadToHeadStatus.NOT_LOCKED, 40.0)
    with pytest.raises(ValidationError):
        fact_player(HeadToHeadStatus.NOT_PLAYED, None, locked_day=MON)


def test_a_row_needs_a_player_and_never_mislabels_an_untapped_one() -> None:
    with pytest.raises(ValidationError):
        FactHeadToHeadRow(rank=1)
    FactHeadToHeadRow(rank=1, mine=fact_player(HeadToHeadStatus.NOT_LOCKED))
    FactHeadToHeadRow(rank=1, theirs=fact_player(HeadToHeadStatus.NOT_KNOWN))
    with pytest.raises(ValidationError):
        FactHeadToHeadRow(rank=1, mine=fact_player(HeadToHeadStatus.NOT_KNOWN))
    with pytest.raises(ValidationError):
        FactHeadToHeadRow(rank=1, theirs=fact_player(HeadToHeadStatus.NOT_LOCKED))
    with pytest.raises(ValidationError):
        FactHeadToHeadRow(rank=0, mine=fact_player())


def sheet(**over: Any) -> FactSheet:
    args: dict[str, Any] = dict(
        league_id=uuid4(), kind=SheetKind.WEEKLY, week=3, from_day=WED, as_of=NOW,
        settings_version=1, points_league=True, games=9, startable=8, my_players=(),
    )  # fmt: skip
    args.update(over)
    return FactSheet(**args)


def test_a_sheet_saved_before_the_field_existed_still_loads() -> None:
    """`latest_fact_sheet` validates the stored JSON minus its hash: a missing field is None."""
    stored = sheet().model_dump(mode="json")
    del stored["head_to_head"]
    loaded = FactSheet.model_validate({k: v for k, v in stored.items() if k != "content_hash"})
    assert loaded.head_to_head is None


def test_a_sheet_with_head_to_head_round_trips_and_changes_its_hash() -> None:
    h = FactHeadToHead(opponent="Them", rows=(FactHeadToHeadRow(rank=1, mine=fact_player()),))
    with_h2h = sheet(head_to_head=h)
    again = FactSheet.model_validate(
        {k: v for k, v in with_h2h.model_dump(mode="json").items() if k != "content_hash"}
    )
    assert again.head_to_head == h
    assert with_h2h.content_hash != sheet().content_hash


# ---- the builder -----------------------------------------------------------------------------


def wp(
    name: str,
    *upcoming: date,
    slot: str = "UTIL",
    average: float | None = 30.0,
    played: tuple[float, ...] = (),
    played_days: tuple[date, ...] | None = None,
    locked: float | None = None,
    locked_day: date | None = None,
    no_projection: tuple[date, ...] = (),
) -> WeekPlayer:
    pid = uuid4()
    pos = (Position.PG,)
    games = tuple((d, GameDistribution(30.0, 9.0)) for d in upcoming)
    lockable = played[-1] if played else None
    return WeekPlayer(
        pid, name, "BOS", pos, slot, PlayerWeek(pid, pos, games), average, lockable,
        locked_points=locked, played_points=played,
        played_days=played_days if played_days is not None else (MON, TUE)[: len(played)],
        locked_day=locked_day, no_projection_days=no_projection,
    )  # fmt: skip


def team(name: str, *players: WeekPlayer) -> TeamWeek:
    return TeamWeek(team_external_id=name, name=name, players=players)


def weekly(mine: TeamWeek, theirs: TeamWeek | None, rules: Any = RULES) -> Any:
    return SimpleNamespace(rules=rules, mine=mine, opponent=theirs)


def only(h: FactHeadToHead | None, side: str, i: int = 0) -> FactHeadToHeadPlayer:
    assert h is not None
    player = getattr(h.rows[i], side)
    assert player is not None
    return player  # type: ignore[no-any-return]


def test_each_state_for_each_team() -> None:
    mine = team(
        "Me",
        wp("Locked", SAT, average=60.0, played=(33.0, 51.0), locked=51.0, locked_day=TUE),
        wp("Playing", SAT, average=50.0, played=(33.0,)),
        wp("Done", average=40.0, played=(20.0, 33.0)),
        wp("Fresh", SAT, average=30.0),
        wp("Idle", average=20.0),
        wp("Unprojected", average=10.0, played=(33.0,), no_projection=(SAT,)),
    )
    theirs = team(
        "Them",
        wp("T Locked", SAT, average=60.0, played=(33.0, 51.0), locked=51.0, locked_day=TUE),
        wp("T Playing", SAT, average=50.0, played=(29.5,)),
        wp("T Done", average=40.0, played=(20.0, 30.0)),
        wp("T Fresh", SAT, average=30.0),
        wp("T Idle", average=20.0),
        wp("T Unprojected", average=10.0, played=(33.0,), no_projection=(SAT,)),
    )
    h = head_to_head(weekly(mine, theirs))
    assert h is not None
    assert h.opponent == "Them"
    assert [r.rank for r in h.rows] == [1, 2, 3, 4, 5, 6]
    for i, (mine_state, their_state) in enumerate(
        [
            (HeadToHeadStatus.LOCKED, HeadToHeadStatus.LOCKED),
            (HeadToHeadStatus.NOT_LOCKED, HeadToHeadStatus.NOT_KNOWN),
            (HeadToHeadStatus.NOT_LOCKED, HeadToHeadStatus.NOT_KNOWN),
            (HeadToHeadStatus.NOT_PLAYED, HeadToHeadStatus.NOT_PLAYED),
            (HeadToHeadStatus.NOT_PLAYED, HeadToHeadStatus.NOT_PLAYED),
            (HeadToHeadStatus.NOT_LOCKED, HeadToHeadStatus.NOT_KNOWN),
        ]
    ):
        assert only(h, "mine", i).status is mine_state
        assert only(h, "theirs", i).status is their_state
    locked = only(h, "mine", 0)
    assert (locked.locked_points, locked.locked_day) == (51.0, TUE)
    assert (locked.expected, locked.sd) == (51.0, 0.0)
    # a team's matched player: expected and sd are lock_in_value's, with the right spread flag
    for side, untold in (("mine", False), ("theirs", True)):
        for i, p in enumerate((mine if side == "mine" else theirs).players):
            expected, variance = lock_in_value(p, untold_spread=untold)
            got = only(h, side, i)
            assert got.expected == round(expected, 1)
            assert got.sd == round(variance**0.5, 1)
    assert only(h, "theirs", 2).sd > 0  # done and untapped: his games' spread is kept
    assert only(h, "mine", 2).sd == 0
    assert only(h, "mine", 2).expected == 33.0
    assert only(h, "mine", 1).games_left == 1
    assert only(h, "mine", 5).games_left == 0
    assert only(h, "mine", 5).games_without_projection == 1
    assert [g.day for g in only(h, "mine", 1).played] == [MON]


def test_bench_ir_and_free_agent_slots_are_left_out() -> None:
    mine = team("Me", wp("Starter"), wp("Bench", slot="BENCH"), wp("Hurt", slot="IR"))
    theirs = team("Them", wp("T Starter"), wp("T Bench", slot="BENCH"))
    h = head_to_head(weekly(mine, theirs))
    assert h is not None
    assert [(r.mine.name, r.theirs.name) for r in h.rows if r.mine and r.theirs] == [
        ("Starter", "T Starter")
    ]
    assert len(h.rows) == 1


def test_uneven_lineups_give_rows_with_one_side() -> None:
    h = head_to_head(weekly(team("Me", wp("A"), wp("B", average=1.0)), team("Them", wp("C"))))
    assert h is not None
    assert [(r.mine is not None, r.theirs is not None) for r in h.rows] == [
        (True, True),
        (True, False),
    ]


def test_a_player_with_too_few_games_has_no_average_and_ranks_last() -> None:
    h = head_to_head(
        weekly(team("Me", wp("New", average=None), wp("Old", average=5.0)), team("Them", wp("X")))
    )
    assert h is not None
    assert only(h, "mine", 0).name == "Old"
    assert only(h, "mine", 1).season_average is None


def test_the_builder_ranks_on_the_unrounded_average() -> None:
    """30.04 and 29.96 round to 30.0 (one decimal) and to 30 (whole): the later name wins only
    on the real average, so rounding where the ranking input is built would flip the pairs."""
    h = head_to_head(
        weekly(
            team("Me", wp("Abe", average=29.96), wp("Zed", average=30.04)),
            team("Them", wp("Cal", average=29.96), wp("Yan", average=30.04)),
        )
    )
    assert h is not None
    assert (only(h, "mine", 0).name, only(h, "theirs", 0).name) == ("Zed", "Yan")
    assert (only(h, "mine", 1).name, only(h, "theirs", 1).name) == ("Abe", "Cal")
    assert only(h, "mine", 0).season_average == only(h, "mine", 1).season_average == 30.0


def test_the_average_is_rounded_to_one_place_only_in_the_facts() -> None:
    h = head_to_head(weekly(team("Me", wp("A", average=44.1234)), team("Them", wp("B"))))
    assert only(h, "mine").season_average == 44.1


@pytest.mark.parametrize(
    "case",
    ["daily", "categories", "no opponent", "no mine", "no theirs", "only bench"],
)
def test_no_facts_when_the_view_does_not_apply(case: str) -> None:
    rules: Any = RULES
    mine, theirs = team("Me", wp("A")), team("Them", wp("B"))
    if case == "daily":
        rules = RULES.model_copy(update={"lineup_mode": LineupMode.DAILY})
    elif case == "categories":
        rules = SimpleNamespace(lineup_mode=LineupMode.LOCK_IN, scoring=SimpleNamespace(weights={}))
    elif case == "no opponent":
        theirs = None  # type: ignore[assignment]
    elif case == "no mine":
        mine = team("Me")
    elif case == "no theirs":
        theirs = team("Them")
    else:
        mine = team("Me", wp("A", slot="BENCH"))
    assert head_to_head(weekly(mine, theirs, rules)) is None


def test_the_opponent_is_never_not_locked_anywhere() -> None:
    mine = team("Me", wp("Mine A", SAT, played=(30.0,)), wp("Mine B", played=(30.0, 31.0)))
    theirs = team(
        "Them",
        wp("Theirs A", SAT, played=(30.0,)),
        wp("Theirs B", played=(30.0, 31.0)),
        wp("Theirs C", no_projection=(SAT,), played=(30.0,)),
    )
    h = head_to_head(weekly(mine, theirs))
    assert h is not None
    their_statuses = {r.theirs.status for r in h.rows if r.theirs}
    assert HeadToHeadStatus.NOT_LOCKED not in their_statuses
    assert their_statuses == {HeadToHeadStatus.NOT_KNOWN}
    card = head_to_head_card(h, daily=True)
    rows: Any = card.data["rows"]
    for row in rows:
        side = row["theirs"]
        if side:
            assert "not locked" not in side["status"].lower()
            assert "Not tapped" in side["status"]
    their_items = [i for i in card.items if i.startswith(("1. Them", "2. Them", "3. Them"))]
    assert their_items
    assert not any("not locked" in i.lower() for i in their_items)
    # the body names the idea once, about "not tapped", never "not locked" for the opponent
    assert "Not tapped" in card.body
    assert "not locked" not in (card.title + card.body).lower()


# ---- the card --------------------------------------------------------------------------------


def make_h2h(mine: list[WeekPlayer], theirs: list[WeekPlayer]) -> FactHeadToHead:
    h = head_to_head(weekly(team("Me", *mine), team("Them", *theirs)))
    assert h is not None
    return h


def text_of(player: WeekPlayer, *, opponent: bool) -> str:
    h = make_h2h(
        [player] if not opponent else [wp("Filler")], [player] if opponent else [wp("Filler")]
    )
    return status_text(only(h, "theirs" if opponent else "mine"))


def test_status_wording() -> None:
    assert text_of(wp("A", locked=51.0, played=(33.0, 51.0), locked_day=TUE), opponent=False) == (
        "Locked Tue at 51.0"
    )
    assert text_of(wp("A", locked=51.0, played=(51.0,), locked_day=None), opponent=True) == (
        "Locked at 51.0"
    )
    mine = text_of(wp("A", SAT, SAT, played=(33.0,)), opponent=False)
    assert mine.startswith("Not locked (Mon 33.0), 2 games from today on, est. ")
    assert " ± " in mine
    theirs = text_of(wp("A", SAT, played=(29.5,)), opponent=True)
    assert theirs.startswith("Not tapped (Mon 29.5), 1 game from today on, est. ")
    assert text_of(wp("A", SAT, SAT, SAT), opponent=False).startswith(
        "No game before today, 3 games from today on, est. "
    )
    assert (
        text_of(wp("A", average=None), opponent=False)
        == "No games before today or from today on this week"
    )
    assert text_of(wp("A", played=(33.0,)), opponent=False) == (
        "Not locked (Mon 33.0), no games from today on, done for the week, est. 33.0"
    )
    done_theirs = text_of(wp("A", played=(20.0, 30.0), played_days=(MON, TUE)), opponent=True)
    assert done_theirs.startswith(
        "Not tapped (Mon 20.0, Tue 30.0), no games from today on, done for the week, est. 30.0 ± "
    )


def out_week(*days: date, ruled_out: int) -> tuple[Any, ...]:
    return tuple(
        (d, GameDistribution(0.0, 0.0, 0.0) if i < ruled_out else GameDistribution(30.0, 9.0))
        for i, d in enumerate(days)
    )


def ruled_out_player(
    name: str, ruled_out: int, total: int, played: tuple[float, ...]
) -> WeekPlayer:
    pid = uuid4()
    pos = (Position.PG,)
    games = out_week(*([SAT] * total), ruled_out=ruled_out)
    return WeekPlayer(
        pid, name, "BOS", pos, "UTIL", PlayerWeek(pid, pos, games), 30.0,
        played[-1] if played else None, played_points=played,
        played_days=(MON, TUE)[: len(played)],
    )  # fmt: skip


@pytest.mark.parametrize("opponent", [False, True])
def test_games_he_is_ruled_out_of_are_said_so_and_he_is_not_done(opponent: bool) -> None:
    def text(ruled: int, total: int, played: tuple[float, ...]) -> str:
        p = ruled_out_player("A", ruled, total, played)
        filler = wp("Filler")
        h = make_h2h([filler], [p]) if opponent else make_h2h([p], [filler])
        player = only(h, "theirs" if opponent else "mine")
        assert player.games_ruled_out == ruled
        assert player.games_left == total
        return status_text(player)

    label = "Not tapped" if opponent else "Not locked"
    assert text(1, 1, (33.0,)).startswith(
        f"{label} (Mon 33.0), 1 game from today on (ruled out), est. 33.0"
    )
    assert "done for the week" not in text(1, 1, (33.0,))
    assert text(2, 2, ()) == "No game before today, 2 games from today on (all ruled out), est. 0.0"
    assert text(1, 3, ()).startswith(
        "No game before today, 3 games from today on (1 ruled out), est. "
    )
    assert "ruled out" not in text(0, 2, (33.0,))
    unprojected = status_text(
        only(make_h2h([wp("A", played=(33.0,), no_projection=(SAT,))], [wp("B")]), "mine")
    )
    assert "ruled out" not in unprojected


def test_a_game_with_no_projection_is_never_called_done() -> None:
    unprojected = text_of(wp("A", played=(33.0,), no_projection=(SAT, SAT)), opponent=False)
    assert "done for the week" not in unprojected
    assert "2 games from today on with no projection" in unprojected
    fresh = text_of(wp("A", no_projection=(SAT,)), opponent=True)
    assert fresh == "No game before today, 1 game from today on with no projection, no estimate"
    mixed = text_of(wp("A", SAT, played=(33.0,), no_projection=(SAT,)), opponent=False)
    assert "1 game from today on, 1 more with no projection" in mixed


def test_a_missing_day_is_left_out_not_a_failure() -> None:
    bare = wp("A", SAT, played=(33.0,), played_days=())
    assert text_of(bare, opponent=False).startswith("Not locked (33.0), 1 game from today on")
    assert text_of(wp("A", locked=40.0, played=(40.0,), played_days=()), opponent=False) == (
        "Locked at 40.0"
    )


def long_team(prefix: str, n: int) -> list[WeekPlayer]:
    return [
        wp(f"{prefix} {'Longname' * 6} {i}", SAT, SAT, average=50.0 - i, played=(33.0, 40.0))
        for i in range(n)
    ]


def test_card_limits_hold_with_long_names_and_a_full_lineup() -> None:
    card = head_to_head_card(make_h2h(long_team("Mine", 13), long_team("Theirs", 13)), daily=True)
    assert card.id == "head-to-head"
    assert card.kind is CardKind.HEAD_TO_HEAD
    assert len(card.title) <= 120
    assert len(card.body) <= 1000
    assert len(card.items) <= MAX_ITEMS
    assert all(len(i) <= MAX_ITEM_LENGTH for i in card.items)
    json.dumps(card.data)  # JSON-safe


def test_items_and_rows_say_the_same_thing() -> None:
    h = make_h2h(
        [wp("Mia", SAT, average=44.1, played=(33.0,)), wp("Max", average=20.0)],
        [wp("Tom", SAT, average=45.0, played=(29.5,))],
    )
    card = head_to_head_card(h, daily=False)
    rows: Any = card.data["rows"]
    assert [r["rank"] for r in rows] == [1, 2]
    expected_items: list[str] = []
    for r in rows:
        for who, key in (("You", "mine"), ("Them", "theirs")):
            s = r[key]
            expected_items.append(
                f"{r['rank']}. {who}: no counterpart"
                if s is None
                else f"{r['rank']}. {who}: {s['name']} ({s['slot']}), {s['average']}. {s['status']}"
            )
    assert list(card.items) == expected_items
    assert rows[1]["theirs"] is None
    assert rows[0]["mine"]["average"] == "avg 44.1"
    assert "taps" not in card.body.lower()  # the weekly card has no "next report" line
    assert "next report" in head_to_head_card(h, daily=True).body
    assert "—" not in card.body + "".join(card.items)


# ---- where the card sits ---------------------------------------------------------------------


def lock_sheet(opponent: OpponentWeek | None = None) -> LockInSheet:
    league = League(user_id=uuid4(), platform=Platform.SLEEPER, external_id="1", season=2027,
                    name="League", my_team_external_id="1")  # fmt: skip
    return LockInSheet(
        league=league, rules=RULES, settings_version=1, for_date=WED, week=3,
        week_start=MON, week_end=date(2026, 11, 8), projection_snapshot_ids=(uuid4(),),
        prior_cv=0.385, starters=(), opponent=opponent,
    )  # fmt: skip


def test_daily_order_is_calls_recap_then_head_to_head_then_opponent_locks() -> None:
    card = head_to_head_card(make_h2h([wp("A")], [wp("B")]), daily=True)
    cards = lock_in_cards(lock_sheet(), [], None, card)
    assert [c.id for c in cards] == ["lock-in-none", "head-to-head"]
    played = OpponentStarter(uuid4(), "Zed", "UTIL", (GameScore(uuid4(), MON, 20.0, True),), None)
    both = lock_in_cards(lock_sheet(OpponentWeek("2", "Them", (played,))), [], None, card)
    assert [c.id for c in both] == ["lock-in-none", "head-to-head", "opponent-locks"]
    # the card never decides whether "lock-in-none" appears
    assert [c.id for c in lock_in_cards(lock_sheet(), [], None, None)] == ["lock-in-none"]


def fact_sheet_with(h: FactHeadToHead | None, mismatch: bool = False) -> FactSheet:
    from fantasy_helper.domain.facts import FactMatchup, FactTotalCheck

    return sheet(
        matchup=FactMatchup(opponent="Them", my_points=1, my_sd=1, their_points=1, their_sd=1,
                            win_probability=0.5),
        banked_checks=(
            (FactTotalCheck(name="Me", mine=True, ours=10.0, reported=50.0, platform="ESPN"),)
            if mismatch
            else ()
        ),
        head_to_head=h,
    )  # fmt: skip


@pytest.mark.parametrize("mismatch", [False, True])
def test_weekly_places_it_after_the_matchup_and_any_mismatch_card(mismatch: bool) -> None:
    h = make_h2h([wp("A")], [wp("B")])
    doc = weekly_report(
        fact_sheet_with(h, mismatch), [], user_id=uuid4(), generated_at=NOW, lock_in=True
    )
    ids = [c.id for c in doc.cards]
    expected = ["weekly-matchup"] + (["weekly-mismatch"] if mismatch else []) + ["head-to-head"]
    assert ids[: len(expected)] == expected
    assert doc.kind is ReportKind.WEEKLY


def test_no_card_without_facts() -> None:
    doc = weekly_report(fact_sheet_with(None), [], user_id=uuid4(), generated_at=NOW)
    assert "head-to-head" not in [c.id for c in doc.cards]
