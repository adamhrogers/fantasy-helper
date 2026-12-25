"""The head-to-head facts (lock-in stage 2, ADR 0037): the pairing engine, the facts and the
builder (no database). The weekly sheet keeps them; no report draws them (ADR 0056). Made-up names
only."""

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
from fantasy_helper.domain.league import LineupMode
from fantasy_helper.domain.player import Position
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.head_to_head import RankedInput, pair_by_rank, rank
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.facts.weekly import TeamWeek, WeekPlayer
from fantasy_helper.pipeline.weekly import head_to_head, lock_in_value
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


def test_games_ruled_out_or_without_a_projection_are_counted_apart() -> None:
    def games(p: WeekPlayer) -> tuple[int, int, int]:
        player = only(head_to_head(weekly(team("Me", p), team("Them", wp("Filler")))), "mine")
        return player.games_left, player.games_ruled_out, player.games_without_projection

    pid, pos = uuid4(), (Position.PG,)
    out, plays = GameDistribution(0.0, 0.0, 0.0), GameDistribution(30.0, 9.0)
    ruled = WeekPlayer(
        pid, "A", "BOS", pos, "UTIL", PlayerWeek(pid, pos, ((SAT, out), (SAT, plays))), 30.0, None,
        played_points=(), played_days=(),
    )  # fmt: skip
    assert games(ruled) == (2, 1, 0)
    assert games(wp("A", SAT, played=(33.0,), no_projection=(SAT,))) == (1, 0, 1)
