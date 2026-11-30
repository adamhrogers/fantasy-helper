"""The saved daily sheet (M4 A5, ADR 0042): hash identity, the writer's view and its size."""

import json
from datetime import UTC, date, datetime, timedelta
from itertools import combinations
from uuid import UUID

from fantasy_helper.domain.facts import (
    _NOT_FOR_WRITER,
    TOKEN_BUDGET,
    DailyFactSheet,
    FactAdds,
    FactCategoryStanding,
    FactLockChoice,
    FactMove,
    FactMovePlayer,
    FactMovePlayerGame,
    FactMoveSet,
    FactRecap,
    FactRecapMatchup,
    FactRecapPickup,
    FactRecapPlayer,
    FactRecapSide,
    FactScoredMove,
    FactTotalsDifference,
    FactUpcomingGame,
    MoveStatus,
)
from fantasy_helper.domain.recommendations import Action

LEAGUE = UUID(int=1)
DAY = date(2026, 12, 3)
AS_OF = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)
LONG = "Firstname-Hyphenated Longsurname-Doublebarrel"  # longer than any real name
STATS = ("PTS", "REB", "AST", "STL", "BLK", "TO", "FGM", "FGA", "FTM", "FTA", "3PM", "OREB")


def _pid(n: int) -> UUID:
    return UUID(int=10_000 + n)


def _recap_player(n: int) -> FactRecapPlayer:
    return FactRecapPlayer(
        player_id=_pid(n),
        name=f"{LONG} {n:02d}",
        nba_team="XYZ",
        value=41.25 + n,
        played=True,
        expected=30.5 + n,
        z=1.75,
        owner="Some Fairly Long Fantasy Team Name",
        slot="UTIL",
        line={s: 10.0 + i for i, s in enumerate(STATS)},
    )


def _full_sheet(**changes: object) -> DailyFactSheet:
    """Every list at its largest: six moves with no shared player and six adds left (63 sets),
    full recap lists, a large roster's lock calls with upcoming games, and long names."""
    moves = tuple(
        FactScoredMove(
            id=f"m{i}",
            add=_pid(100 + i),
            add_name=f"{LONG} A{i}",
            drop=_pid(200 + i),
            drop_name=f"{LONG} D{i}",
            gain=10.0 - i + 0.123456789,
            games_added=2,
        )
        for i in range(1, 7)
    )
    base = 812.3456789
    sets = tuple(
        FactMoveSet(
            move_ids=tuple(m.id for m in combo),
            points=base + sum(m.gain for m in combo),
        )
        for size in range(1, 7)
        for combo in combinations(moves, size)
    )
    games = tuple(FactMovePlayerGame(day=DAY + timedelta(days=d), expected=31.25) for d in range(4))
    move_players = tuple(
        FactMovePlayer(
            player_id=_pid(n),
            name=f"{LONG} {n}",
            nba_team="XYZ",
            slot="FA" if n < 200 else "UTIL",
            positions=("PG", "SG", "SF"),
            per_game=31.25,
            games=games,
        )
        for n in sorted([100 + i for i in range(1, 7)] + [200 + i for i in range(1, 7)])
    )
    upcoming = tuple(
        FactUpcomingGame(day=DAY + timedelta(days=d), mean=35.5, sd=9.25, play_probability=0.95)
        for d in range(1, 5)
    )
    lock_choices = tuple(
        FactLockChoice(
            dedupe_key=f"lock:{LEAGUE}:{_pid(300 + i)}:{DAY}",
            player_id=_pid(300 + i),
            player=f"{LONG} L{i}",
            action=Action.PASS,
            baseline_action=Action.LOCK,
            score=44.5,
            value_of_waiting=46.25,
            margin=1.75,
            near_tie=False,
            confidence=0.62,
            expected_value=46.25,
            games_left=4,
            deadline=AS_OF + timedelta(hours=9, minutes=i),
            upcoming=upcoming,
        )
        for i in range(16)
    )
    side = FactRecapSide(name="Some Fairly Long Fantasy Team Name", day_points=245.5,
                         week_points=812.25, platform_week_points=810.0)  # fmt: skip
    recap = FactRecap(
        game_day=DAY - timedelta(days=1),
        week=7,
        games=15,
        lineup_known=True,
        unit="points",
        good_line=38.5,
        my_starters=tuple(_recap_player(i) for i in range(10)),
        my_bench=tuple(_recap_player(10 + i) for i in range(6)),
        standouts=tuple(_recap_player(20 + i) for i in range(5)),
        beat=tuple(_recap_player(30 + i) for i in range(3)),
        missed=tuple(_recap_player(40 + i) for i in range(3)),
        expected_but_sat=tuple(_recap_player(50 + i) for i in range(3)),
        pickups=tuple(
            FactRecapPickup(
                player=_recap_player(60 + i),
                added_by=side.name,
                added_on=DAY - timedelta(days=2),
                kind="waiver",
            )
            for i in range(4)
        ),
        matchup=FactRecapMatchup(
            mode="lock_in",
            week=7,
            final=False,
            opponent=side.name,
            me=side,
            them=side,
            day_points_are="game scores before locks",
            platform="espn",
            categories=FactCategoryStanding(leading=STATS[:4], trailing=STATS[4:8], tied=STATS[8:]),
            differences=(FactTotalsDifference(side="me", what="week", ours=812.25, theirs=810.0),),
        ),
    )
    fields: dict[str, object] = {
        "id": UUID(int=99),
        "league_id": LEAGUE,
        "for_date": DAY,
        "week": 7,
        "as_of": AS_OF,
        "settings_version": 3,
        "projection_snapshot_ids": (UUID(int=7), UUID(int=8)),
        "points_league": True,
        "lock_in": False,
        "first_tip_utc": AS_OF + timedelta(hours=9),
        "recap": recap,
        "lock_choices": lock_choices,
        "adds": FactAdds(allowed=7, left=6),
        "move_status": MoveStatus.SCORED,
        "min_gain": 1.0,
        "no_move_points": base,
        "moves": moves,
        "move_sets": sets,
        "engine_plan": tuple(
            FactMove(
                add=m.add,
                add_name=m.add_name,
                drop=m.drop,
                drop_name=m.drop_name,
                gain=round(m.gain, 1),
                games_added=m.games_added,
            )
            for m in moves
        ),
        "move_players": move_players,
    }
    fields.update(changes)
    return DailyFactSheet.model_validate(fields)


def test_a_full_size_sheet_fits_the_token_budget() -> None:
    sheet = _full_sheet()
    assert len(sheet.move_sets) == 63
    tokens = sheet.approx_tokens()
    print(f"full-size daily sheet: about {tokens} tokens for the writer, {sheet.saved_bytes()} B")  # noqa: T201 (shown with -s)
    assert tokens <= TOKEN_BUDGET


def test_id_and_as_of_leave_the_hash_alone() -> None:
    sheet = _full_sheet()
    same = _full_sheet(id=UUID(int=12345), as_of=AS_OF + timedelta(hours=3))
    assert same.content_hash == sheet.content_hash


def test_the_date_and_every_fact_move_the_hash() -> None:
    sheet = _full_sheet()
    changed = [
        _full_sheet(for_date=DAY + timedelta(days=1)),
        _full_sheet(week=8),
        _full_sheet(settings_version=4),
        _full_sheet(projection_snapshot_ids=(UUID(int=7),)),
        _full_sheet(lock_choices=()),
        _full_sheet(recap=None),
        _full_sheet(min_gain=0.5),
        _full_sheet(
            no_move_points=sheet.no_move_points + 1,  # type: ignore[operator]
            move_sets=tuple(s.model_copy(update={"points": s.points + 1}) for s in sheet.move_sets),
        ),
        _full_sheet(move_players=sheet.move_players[1:]),
    ]
    hashes = {c.content_hash for c in changed}
    assert sheet.content_hash not in hashes
    assert len(hashes) == len(changed)


def test_the_round_trip_keeps_totals_and_hash_exactly() -> None:
    sheet = _full_sheet()
    stored = json.loads(sheet.model_dump_json())  # as saved: the hash is a stored column too
    again = DailyFactSheet.model_validate({k: v for k, v in stored.items() if k != "content_hash"})
    assert again == sheet
    assert again.content_hash == sheet.content_hash
    assert [s.points for s in again.move_sets] == [s.points for s in sheet.move_sets]
    assert again.no_move_points == sheet.no_move_points


def test_the_writer_view_leaves_out_what_the_writer_must_not_see() -> None:
    sheet = _full_sheet()
    view = sheet.writer_view()
    assert not (_NOT_FOR_WRITER & view.keys())
    assert {"move_sets", "no_move_points", "content_hash", "as_of", "id"}.isdisjoint(view)
    # Gains are rounded for display; the saved sheet keeps them unrounded.
    moves = view["moves"]
    assert isinstance(moves, list)
    gains = [m["gain"] for m in moves if isinstance(m, dict)]
    assert gains == [round(m.gain, 1) for m in sheet.moves]
    for text in (json.dumps(view), sheet.model_dump_json()):
        assert "sleeper_shows" not in text
        assert "reported_points" not in text
