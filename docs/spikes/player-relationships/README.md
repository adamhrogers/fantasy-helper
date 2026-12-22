# Spike: do teammate absences and defense vs position predict anything?

**Status:** done, 2026-12-22. **None of the relationship effects passed, so none should be built.** The protocol was written before the full run and is unchanged. Approved by Adam, 2026-12-22 ("Test now, build after chat"). Offline only: no app code, no database writes, no model calls. The plan it belongs to is the doc "Player relationships: plan and timing".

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

## Results, parts 1 to 3 (run 2026-12-22, games through 2026-12-20)

**Short version:** a teammate's absence matters, but only as a league average. The pair's own history adds nothing, and neither does defense vs position.

### Absences

Average change for a teammate when a regular is out (filtered absences, 2023-24 to 2025-26): about +2 minutes and +2 to +2.6 fantasy points at the same position, and about +0.8 minutes and +1 point at another position. The two leagues' scoring gives nearly the same numbers.

Mean absolute error of the predicted change, in the ESPN league's points. Lower is better.

| Period | Pairs (absent regulars) | No adjustment | Raw pair effect | League average | Blend |
|---|---|---|---|---|---|
| 2023-24 to 2024-25 | 159 (34) | 4.45 | 5.24 | **4.10** | 4.13 |
| 2024-25 to 2025-26 | 190 (43) | 4.53 | 6.12 | **4.28** | 4.54 |
| 2025-26 to 2026-27 so far | 57 (12) | 5.32 | 7.48 | **5.20** | 5.75 |
| 2023-24, first half to second | 152 (25) | 5.49 | 7.01 | **5.31** | 5.34 |
| 2024-25, first half to second | 142 (26) | 5.51 | 7.58 | **5.42** | 5.59 |
| 2025-26, first half to second | 148 (24) | 5.71 | 8.31 | **5.50** | 5.82 |

- **The raw pair effect is worse than no adjustment in all six periods,** and the interval excludes zero each time.
- **The league average beats no adjustment in all six.** The interval excludes zero in three of them (ESPN scoring). The gain is small: 0.1 to 0.35 points on an error of about 5.
- **The blend never beats the league average** with an interval above zero, in either league, with or without the filters. It is often worse. A pair's effect in one period barely correlates with the next (-0.11 to +0.20 in ESPN scoring).
- **Using every absence** gives larger average effects and the same ranking, with one exception: in ESPN scoring the blend is level with the average for the first half to second half of 2023-24.

### Defense

First half of a season to the second, per player-game, about 10,000 games a season:

- **Team defense helps a little.** It lowers the error by 0.04 to 0.08 points on about 11 (ESPN scoring) in the three full seasons, with the interval above zero. This season is too short to tell.
- **Position adds nothing.** After team defense, the shrunk position effect is close to zero, and the change in error is 0.000 to 0.002 points. The interval never excludes zero in a useful way.

## Extra check: Sleeper's archived projections (not in the protocol)

`part4_past.py` runs part 4's comparison on three seasons, using the per-game projections Sleeper still serves for past weeks. **The projections already account for absent regulars.**

Minutes, for teammates who played:

| Season | Actual minus projected, every regular available | Actual minus projected, a regular out | What our effect would add | Error before and after adding it |
|---|---|---|---|---|
| 2024-25 | -0.64 | -0.58 | +2.16 | 4.55 to 5.11 |
| 2025-26 | -0.65 | -0.63 | +2.17 | 4.39 to 5.01 |
| 2026-27 so far | -0.48 | -0.61 | +1.70 | 4.45 to 4.78 |

- **The projection is about as accurate with a regular out as without.** Adding our effect counts the absence twice.
- **Fantasy points say the same.** Adding the effect raises the error by about 0.3 to 0.5 points in both leagues' scoring, every season, and the interval excludes zero each time. It also hurts for absences of a week or less.
- **One caveat keeps this from settling it.** Sleeper re-saves each week's projections the Monday after, so nobody can check when a number was last changed. It may include news that came out just before tip-off, after our pulls. "Out" here means the player missed the game and the archive has no stats projected for him.

## Part 4: our own saved projections (run 2026-12-22)

**Short version:** the projections we already save include the absence by the time the injury status does. Adding our effect makes them worse, so it fails the pass mark.

The export has 9,796 player-games in 303 games, 2026-11-05 to 2026-12-20. Sleeper's projection exists for 97% of them at tip-off and 94% at 8 a.m.

For teammates of a regular listed out, scored in fantasy points:

| Saved at | League | Player-games (absent regulars) | Error, projection alone | Error, plus our effect | Improvement (95% interval) |
|---|---|---|---|---|---|
| Tip-off | ESPN | 2,288 (67) | 10.37 | 10.60 | -0.23 (-0.31 to -0.15) |
| Tip-off | Sleeper | 2,288 (67) | 8.94 | 9.14 | -0.21 (-0.28 to -0.13) |
| 8 a.m. | ESPN | 1,802 (47) | 10.40 | 10.56 | -0.16 (-0.26 to -0.07) |
| 8 a.m. | Sleeper | 1,802 (47) | 8.96 | 9.10 | -0.15 (-0.24 to -0.06) |

At tip-off, ESPN scoring, players beat the projection by -0.10 points with a regular out and by -0.03 with every regular available. There is nothing left for the effect to add.

### What does help: a fresh projection after late news

In 85 team games, a regular was ruled out after the 8 a.m. view. For his teammates, in ESPN scoring:

| Teammates counted | Player-games (absent regulars) | Actual minus morning projection | Actual minus last projection | Error, morning to last (95% interval of the gain) |
|---|---|---|---|---|
| Everyone who played | 842 (54) | +4.28 | +1.43 | 11.04 to 10.54 (+0.16 to +0.89) |
| Projected to play both times | 728 (54) | +3.40 | +0.66 | 11.00 to 10.77 (-0.15 to +0.60) |

- **The morning projection is too low by 3 to 4 points for these teammates,** and the later pull removes most of that. Teams without a late absence were off by less than 1 point.
- **The gain in average error is clear only when everyone who played is counted.** That group includes players the morning pull had at zero.
- **Our effect helps the stale morning number a little** (0.14 to 0.17 points, interval above zero), but no more than a fresh pull does.
- This view was added before the data was read, but it has no pass mark. The comparison groups and the "both times" version were added afterwards.

**Q6 from the M1 spike is answered:** Sleeper's per-game projections react to an injury the same day, by our evening pull. ESPN's season projections weren't checked.

## Decision

| Feature | Result |
|---|---|
| Pair-specific absence effects | **Don't build** |
| Defense vs position | **Don't build** |
| League-average absence effects | **Don't build** |
| Rescore moves on the evening pull when a regular is ruled out | **Worth planning.** It uses data the app already saves at 17:17 Eastern. |

## Limits

- An absence is worked out from box scores, not injury reports, so the filters only approximate "injured". The file's `reason` column is mostly a default value.
- Positions are ESPN's guard, forward and center.
- Effects are averages over games the teammate played. They say nothing about whether he plays.
- Absences aren't random, so these are associations.
- Parts 1 to 3 follow a pilot on the same seasons.
- Our saved Sleeper rows hold no projected minutes, so part 4 couldn't score minutes. It also picks players by their average minutes before that day (12 or more) instead of projected minutes. This was changed after the first run returned no rows.
- Part 4 covers about six weeks of one season.
