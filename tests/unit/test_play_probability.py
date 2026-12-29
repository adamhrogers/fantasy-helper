"""A game he may miss: the chance of a 0 counts in the spread, not only in the average."""

import pytest

from fantasy_helper.engine.distributions import GameDistribution


def test_a_healthy_games_variance_is_its_spread_squared() -> None:
    assert GameDistribution(25.0, 9.0).variance == pytest.approx(81.0)


def test_a_game_he_may_miss_varies_more() -> None:
    game = GameDistribution(25.0, 9.0, 0.76)
    # 0.76 * (81 + 625) - 19^2
    assert game.expected == pytest.approx(19.0)
    assert game.variance == pytest.approx(175.56)


def test_a_game_he_sits_never_varies() -> None:
    assert GameDistribution(25.0, 9.0, 0.0).variance == 0.0
