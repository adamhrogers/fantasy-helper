"""A game he may miss: the chance of a 0 counts in the spread, not only in the average."""

import pytest

from fantasy_helper.engine.distributions import GameDistribution, settled
from fantasy_helper.engine.win_probability import likely_range


def test_a_healthy_games_variance_is_its_spread_squared() -> None:
    assert GameDistribution(25.0, 9.0).variance == pytest.approx(81.0)


def test_a_game_he_may_miss_varies_more() -> None:
    game = GameDistribution(25.0, 9.0, 0.76)
    # 0.76 * (81 + 625) - 19^2
    assert game.expected == pytest.approx(19.0)
    assert game.variance == pytest.approx(175.56)


def test_a_game_he_sits_never_varies() -> None:
    assert GameDistribution(25.0, 9.0, 0.0).variance == 0.0


def test_settling_a_game_changes_only_one_he_may_miss() -> None:
    unsure = GameDistribution(25.0, 9.0, 0.45)
    assert settled(unsure, plays=True) == GameDistribution(25.0, 9.0)
    assert settled(unsure, plays=False).expected == 0.0
    for sure in (GameDistribution(25.0, 9.0), GameDistribution(25.0, 9.0, 0.0)):
        assert settled(sure, plays=True) == settled(sure, plays=False) == sure


def test_the_likely_range_is_wider_in_a_lock_in_league() -> None:
    assert likely_range(1000.0, 50.0) == pytest.approx((915.0, 1085.0))
    assert likely_range(400.0, 25.0, lock_in=True) == pytest.approx((340.0, 460.0))


def test_points_already_banked_cant_be_lost() -> None:
    assert likely_range(100.0, 50.0, banked=90.0)[0] == 90.0
    assert likely_range(100.0, 50.0, banked=10.0)[0] == pytest.approx(15.0)
