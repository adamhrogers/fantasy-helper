"""How likely a listed player is to play a game that is projected for him (ADR 0065)."""

from datetime import date
from uuid import uuid4

import pytest

from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.facts.availability import chance_to_play, games_missed
from fantasy_helper.storage.tables import PlayerGameStatRow

OUT = InjuryStatus.OUT


@pytest.mark.parametrize(
    ("missed", "chance"), [(0, 0.60), (1, 0.60), (2, 0.45), (3, 0.45), (4, 0.20), (30, 0.20)]
)
def test_the_longer_he_has_been_out_the_less_likely_he_plays(missed: int, chance: float) -> None:
    assert chance_to_play(OUT, missed) == chance
    assert chance_to_play(InjuryStatus.SUSPENDED, missed) == chance


def test_a_player_with_no_box_score_this_season_has_been_out_for_long() -> None:
    assert chance_to_play(OUT, None) == 0.20


def test_games_missed_count_only_for_a_player_who_is_out() -> None:
    assert chance_to_play(InjuryStatus.DAY_TO_DAY, 10) == 0.76
    assert chance_to_play(InjuryStatus.ACTIVE, 10) == 1.0
    assert chance_to_play(None, 10) == 1.0


def test_games_missed_start_again_after_he_plays_and_stop_at_the_day_asked() -> None:
    back, never = uuid4(), uuid4()

    def row(player, day: int, played: bool) -> PlayerGameStatRow:  # type: ignore[no-untyped-def]
        return PlayerGameStatRow(player_id=player, game_date=date(2026, 11, day), played=played)

    rows = [
        row(back, 1, False), row(never, 1, False), row(back, 3, True), row(never, 3, False),
        row(back, 5, False), row(back, 7, False), row(back, 9, True),
    ]  # fmt: skip
    assert games_missed(rows, date(2026, 11, 8)) == {back: 2, never: 2}
    assert games_missed(rows, date(2026, 11, 4)) == {back: 0, never: 2}
