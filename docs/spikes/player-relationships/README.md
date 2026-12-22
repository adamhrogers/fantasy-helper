# Spike: do teammate absences and defense vs position predict anything?

**Status:** protocol written 2026-12-22, before the full run. Results go below it. Approved by Adam, 2026-12-22 ("Test now, build after chat"). Offline only: no app code, no database writes, no model calls. The plan it belongs to is the doc "Player relationships: plan and timing".

A throwaway pilot ran first, with a generic points formula. It found that last season's raw pair effect predicts worse than no adjustment. The rules below were fixed after that pilot and before the run in league scoring, so parts 1 to 3 confirm a finding and are not a blind test. Part 4 had not been looked at in any form.

## Protocol

**Data:** ESPN box scores for 2023-24 to 2026-27 from the [SportsDataverse releases](https://github.com/sportsdataverse/sportsdataverse-data) (CC BY 4.0), regular season only. Fantasy points come from the app's own `engine.scoring`, with the weights of the two recorded points leagues (one ESPN, one Sleeper).

**An absence:** a regular (24 or more minutes a game over 15 or more games for that team) has no minutes in a team game between his first and last game for the team. The main analysis keeps absences that:
- are part of a run of at least two missed team games, which drops most rest days
- have at most one other regular missing

Every absence is used in a second run, to see if the answer depends on those filters.

**An effect:** a teammate's average in those games, minus his average in games the regular played. He needs 5 games without him (3 in half seasons and in 2026-27), 10 with him, and 12 minutes a game.

**Predictions compared**, each made only from the earlier period:
1. no adjustment
2. the pair's raw effect
3. the league average, split by same or different position (guard, forward, center)
4. the blend: the league average, moved toward the raw effect by `t² / (t² + se²)`, where `se` is the pair's standard error and `t²` is the spread between pairs left after removing noise

**Periods:** each season to the next, and first half to second half within a season.

**Score:** mean absolute error over pairs. Ranges are 95% bootstrap intervals that resample absent players, because one absence affects many teammates.

**Defense:** first half to second half of each season. For each player-game, the error of his own first-half average is compared with that average plus the opponent's first-half team effect, and with that plus the position effect. Both effects are shrunk the same way. Intervals resample opponents.

**Part 4, against the projections:** for games since 2026-11-06, use the last Sleeper per-game projection and the last injury statuses saved before tip-off. When a regular was listed out before tip-off, compare the projection's error with the error after adding the effect from earlier seasons.

## Pass marks

- **Build absence effects** only if part 4 lowers the average error and the 95% interval of the improvement stays above zero.
- **Build pair-specific effects** only if the blend beats the league average in the same way.
- **Build defense vs position** only if it beats team defense in the same way.
- **Too few games to tell** means running it again in late January, not building.
