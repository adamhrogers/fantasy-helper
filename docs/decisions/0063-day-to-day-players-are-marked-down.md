# ADR 0063: Day to day players are marked down 24% in the week ahead

**Status:** Accepted · 2026-12-28 · builds on ADRs 0011 and 0061

## Decision
- **A player whose latest status is day to day is good for 76% of his projection** in each game left this week. The model says he plays with a 76% chance and scores as usual when he does (`GameDistribution.play_probability`), so his spread, an add's confidence and the chance to win allow for it too. Claude's prompt says a player "is projected for" that number, not that he "averages" it.
- **Where:** the weekly sheet (`facts/weekly.py`), so adds, drops, both teams' projected totals, the chance to win and player values. In every league. A categories league counts his games at the same rate.
- **Not in** lock or pass calls, rest of season adds, or last night's "expected". None of those was tested.
- **One number for one status.** We store questionable, doubtful and probable all as day to day.

## Why
The projections run too high for these players. The app only left out players listed out or suspended.

- **Past seasons, 2018-19 to 2025-26:** among the 10 most projected free agents each morning, those listed questionable, doubtful or probable scored 24% less of their projection than healthy ones. The 24% comes from here only.
- **This season's 37 saved mornings with seven finished days after them:** day to day players scored 33% less than Sleeper's seven-day projection, against 4% less for healthy ones (870 player mornings, 231 players). Taking 24% off cut the squared error by 31% (95% interval 20% to 43%), in both leagues' scoring and in both months. The pass mark was written first.
- **Left out of that test:** 1,052 day to day player mornings with no box score this season, 206 under 5 games and 35 projected at zero.

**Then the daily run was replayed,** engine only, on this season's 44 saved mornings, with and without it. It changed little, and it doesn't show that the suggestions got better or worse:

| | Without | With |
|---|---|---|
| Adds suggested | 47 | 50 |
| Lead over the simple add rule, where they differ | +26.7 [-0.2, 53.8], 17 adds | +22.8 [1.9, 50.1], 20 adds |
| Lead over the simple add rule, every graded add | +15.7, 29 adds | +14.2, 32 adds |
| Add confidence (Brier, lower is better) | 0.202 | 0.200 |
| Chance to win (Brier, 7 matchups) | 0.125 | 0.121 |

Doing the same in lock or pass calls was replayed too. It changed no choice's result, so it was left out.

## Rejected
- **Never suggesting a day to day player.** Tested first, and it failed its pass mark: +12.6 points a changed pick in 2023-24 to 2025-26, interval -9.7 to 35.9.
- **Taking off the 33% seen this season.** It would fit the number to the season it's checked on.
- **Different numbers for questionable, doubtful and probable.** They do differ, about 20 to 30%, 40 to 50% and 10%, but we don't store them apart yet.

## Consequences
- The test used the raw projection. The app blends it with his own average first, and takes the 24% off the blend.
- The simple add rule the calls are graded against sees the lower number too.
- The app labels a player "Day to day", "Out" or "Suspended" wherever he shows by name for the days ahead: moves, rest of season adds, the roster and lock-in cards. It is his listing that morning. A move keeps the gain it was first logged with that week, so the label never says that this gain was lowered. Claude isn't told.
