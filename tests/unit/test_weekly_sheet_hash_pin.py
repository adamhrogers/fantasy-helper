"""The weekly FactSheet's hash is pinned (M4 A5, step 0).

Saved sheets are identified by their hash, so a change to `FactSheet` (a new field, even one
with a default) or to the hash helper would make every rerun store a new row. The value below
was taken from the code before A5 changed anything. It must never change.
"""

from datetime import UTC, date, datetime
from uuid import UUID

from fantasy_helper.domain.facts import (
    FactAdds,
    FactDay,
    FactLeftOut,
    FactMatchup,
    FactMove,
    FactNoGames,
    FactPlayer,
    FactSheet,
    FactTotalCheck,
    LeftOut,
    SheetKind,
)

PINNED = "f9bbdcf08c4fe65e084a264850f3b948fb191fa370551da3b3fb9b34422cfe78"


def _id(n: int) -> UUID:
    return UUID(int=n)


def pinned_sheet() -> FactSheet:
    return FactSheet(
        id=_id(1),
        league_id=_id(2),
        kind=SheetKind.WEEKLY,
        week=7,
        from_day=date(2026, 11, 30),
        as_of=datetime(2026, 11, 30, 11, 17, tzinfo=UTC),
        settings_version=3,
        projection_snapshot_ids=(_id(10), _id(11)),
        points_league=True,
        games=31,
        startable=27,
        days=(
            FactDay(
                day=date(2026, 11, 30),
                games=6,
                started=5,
                slots=5,
                left_out=(
                    FactLeftOut(name="Bench Guard", reason=LeftOut.OUTRANKED, in_lineup=False),
                ),
            ),
            FactDay(day=date(2026, 12, 1), games=3, started=3, slots=5),
        ),
        without_games=(FactNoGames(name="Idle Center", nba_team="AAA"),),
        matchup=FactMatchup(
            opponent="Other Team",
            my_points=812.4,
            my_sd=61.2,
            their_points=790.1,
            their_sd=58.9,
            my_banked=120.5,
            their_banked=99.0,
            win_probability=0.601,
        ),
        adds=FactAdds(allowed=4, left=2),
        banked_checks=(
            FactTotalCheck(name="My Team", mine=True, ours=120.5, reported=121.0, platform="ESPN"),
        ),
        my_players=(
            FactPlayer(
                player_id=_id(20), name="Star Forward", nba_team="BBB", slot="F", games=3,
                started=3, per_game=44.2, value_over_replacement=18.3,
            ),
            FactPlayer(
                player_id=_id(21), name="Bench Guard", nba_team="CCC", slot="BE", games=4,
                started=2, per_game=19.8, value_over_replacement=-1.4,
            ),
        ),
        free_agents=(
            FactPlayer(
                player_id=_id(30), name="Free Wing", nba_team="DDD", slot="FA", games=4,
                started=0, per_game=22.1,
            ),
        ),
        moves=(
            FactMove(
                add=_id(30), add_name="Free Wing", drop=_id(21), drop_name="Bench Guard",
                gain=12.3, games_added=2,
            ),
        ),
    )  # fmt: skip


def test_the_weekly_sheet_hash_never_changes() -> None:
    assert pinned_sheet().content_hash == PINNED
