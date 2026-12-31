"""One game's fantasy points as a distribution, in a league's own scoring. Pure functions.

v1 (M2): the mean blends the provider's projection for that game (scored by the league's rules,
plus the expected value of its threshold bonuses) with the player's own average this season: the
projection counts as PROJECTION_GAMES games of evidence, each game played counts as one. Early
in the season the projection leads; as games pile up, what he actually does takes over. (On
2026-11-06 a provider projected a bench player at 28.4 a game who'd averaged 10.9.) The spread
comes from his own box scores, shrunk toward a league-wide prior. A game the provider expects
him to sit is a 0.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from fantasy_helper.domain.league import ScoringRules
from fantasy_helper.domain.stats import Stat, StatLine
from fantasy_helper.engine.scoring import projected_points

PRIOR_GAMES = 5.0  # how many games' worth of weight the prior spread gets
PROJECTION_GAMES = 10.0  # how many games' worth of evidence a projection is
DEFAULT_CV = 0.32  # spread / mean of a game's fantasy points, used until there's data
DAY_TO_DAY_PLAYS = 0.76  # how much of his projection a day to day player is good for (ADR 0063)
# How often a player still listed out plays a game he is projected for, by how many of his team's
# games in a row he has missed: up to (this many, this often). ADR 0065.
OUT_PLAYS = ((1, 0.60), (3, 0.45))
LONG_OUT_PLAYS = 0.20
MIN_PRIOR_SAMPLE = 30  # players with 5+ games needed before the league's own prior is trusted


@dataclass(frozen=True)
class GameDistribution:
    """Fantasy points for one game: with `play_probability` he plays and scores about
    Normal(mean, sd); otherwise he scores 0."""

    mean: float
    sd: float
    play_probability: float = 1.0

    @property
    def expected(self) -> float:
        return self.play_probability * self.mean

    @property
    def variance(self) -> float:
        """Of the 0-or-Normal game, the chance he sits included."""
        return self.play_probability * (self.sd**2 + self.mean**2) - self.expected**2


def settled(game: GameDistribution, *, plays: bool) -> GameDistribution:
    """The game once it is known whether he plays. One that was already sure stays as it is."""
    if not 0 < game.play_probability < 1:
        return game
    return replace(game, play_probability=1.0 if plays else 0.0)


def out_plays(missed: int) -> float:
    """The chance that a player listed out plays a game he is projected for, after `missed` games
    in a row on the bench. The longer he has been out, the less likely."""
    return next((plays for most, plays in OUT_PLAYS if missed <= most), LONG_OUT_PLAYS)


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def normal_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def sample_sd(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


def shrunk_sd(
    history: Sequence[float], mean: float, prior_cv: float, prior_games: float = PRIOR_GAMES
) -> float:
    """The player's spread, pulled toward prior_cv * mean: with n games, the data has weight n
    and the prior has weight `prior_games`."""
    prior_var = (prior_cv * max(mean, 0.0)) ** 2
    observed = sample_sd(history)
    if observed is None:
        return math.sqrt(prior_var)
    n = len(history)
    return math.sqrt((n * observed**2 + prior_games * prior_var) / (n + prior_games))


def league_cv(
    histories: Sequence[Sequence[float]], min_games: int = 5, min_mean: float = 20.0
) -> float:
    """The typical spread-to-mean ratio of game scores across rostered-caliber players (mean of
    at least `min_mean` points, 5+ games), as the median, so a few erratic players don't set it.
    Bench players swing far more relative to their small averages (median 0.47 against 0.385
    for 20+ on 2026-11-06), so they'd overstate a starter's spread. DEFAULT_CV until there's
    enough data."""
    ratios = []
    for games in histories:
        if len(games) >= min_games:
            mean = sum(games) / len(games)
            sd = sample_sd(games)
            if mean >= min_mean and sd is not None:
                ratios.append(sd / mean)
    if len(ratios) < MIN_PRIOR_SAMPLE:
        return DEFAULT_CV
    ratios.sort()
    middle = len(ratios) // 2
    return ratios[middle] if len(ratios) % 2 else (ratios[middle - 1] + ratios[middle]) / 2


def expected_bonus(
    projection: StatLine, scoring: ScoringRules, stat_sds: dict[Stat, float]
) -> float:
    """Each of the league's bonuses times the chance this game reaches its threshold, with the
    stat about Normal(projected, its spread). No bonuses in the league: 0."""
    total = 0.0
    for bonus in scoring.bonuses:
        mean = projection.get(bonus.stat, 0.0)
        sd = stat_sds.get(bonus.stat, 0.0)
        if sd <= 0:
            reached = 1.0 if mean >= bonus.threshold else 0.0
        else:
            reached = 1.0 - normal_cdf((bonus.threshold - mean) / sd)
        total += bonus.points * reached
    return total


def game_distribution(
    projection: StatLine | None,
    scoring: ScoringRules,
    *,
    history: Sequence[float],
    stat_sds: dict[Stat, float],
    prior_cv: float,
    play_probability: float = 1.0,
) -> GameDistribution:
    """One upcoming game. `projection` is the provider's per-game stat line; an empty one means
    the provider doesn't expect him to play. `play_probability` is for a game he may miss."""
    if not projection:
        return GameDistribution(mean=0.0, sd=0.0, play_probability=0.0)
    projected = projected_points(projection, scoring) + expected_bonus(
        projection, scoring, stat_sds
    )
    mean = blended_mean(projected, history)
    return GameDistribution(
        mean=mean, sd=shrunk_sd(history, mean, prior_cv), play_probability=play_probability
    )


def blended_mean(projected: float, history: Sequence[float]) -> float:
    """The projection weighted as PROJECTION_GAMES games, plus each game he's played."""
    if not history:
        return projected
    n = len(history)
    return (PROJECTION_GAMES * projected + sum(history)) / (PROJECTION_GAMES + n)
