"""The one rule both reports use to pick a player's locked game (ADR 0034)."""

from uuid import uuid4

from fantasy_helper.domain.locks import first_locked_game


def test_the_first_tapped_game_that_qualifies_wins_whatever_the_game_order() -> None:
    early, late, other = uuid4(), uuid4(), uuid4()
    assert first_locked_game([late, early], {early, late}) == late  # the later game, tapped first
    assert first_locked_game([other, late, early], {early, late}) == late  # skips what can't count
    assert first_locked_game([early, late], {late}) == late


def test_no_tap_that_qualifies_means_no_lock() -> None:
    assert first_locked_game([], {uuid4()}) is None
    assert first_locked_game([uuid4()], set()) is None
    assert first_locked_game([uuid4()], {uuid4()}) is None
