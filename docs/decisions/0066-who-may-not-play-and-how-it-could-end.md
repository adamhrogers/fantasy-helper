# ADR 0066: The app shows how a matchup could end, and who may not play

**Status:** Accepted · 2026-12-31 · builds on ADRs 0054, 0063 and 0065 · the widths below are replaced by [ADR 0070](0070-the-chance-to-win-is-widened-by-how-far-finals-land.md)

## Decision
- **A range for each team's final points that should hold 8 finals in 10:** the projection, give or take 1.7 spreads in a daily league and 2.4 in a lock-in league. The spread is the matchup's own (`my_sd`, `their_sd`), so it holds each game's normal ups and downs and, through `play_probability`, who may not play. It never goes below the points already banked, or locked in a lock-in league. There is none while a day's lineup is missing, because the totals aren't finals then.
- **For each player who may miss a game, on either team, three numbers:** his team's points if he sits (0), as the projection counts him now, and if he plays every one of those games. The two ends come with my chance to win.
- **Each is the week worked out again** by the same code as the projection (`week_forecast`), so a bench player takes the slot when he can. It isn't his average times his games.
- **When a second run finds the numbers an earlier run logged that morning** (ADR 0054), the range goes around the logged totals, and the players are left out, because they were worked out from another week. When no chance to win was logged, the list shows none either.
- **Left out:** a player who changes his team's total by less than 1 point, such as one who wouldn't start.
- **They follow a recalculation** (ADR 0064), like the totals and the chance to win.
- **Where:** saved with the morning's screen (`my_range`, `their_range`, `swings` on `LeagueScreen`) and drawn in one card under the matchup. The players are a tap away, so the moves stay near the top. Points leagues only, daily and lock-in. A categories league has no projected total.

## Why
Adam asked for it on 2026-12-31: what a player who is out adds if he plays, what happens if he doesn't, the estimate in between that the app uses, and a range of final points.

**The widths are measured, because the spread alone is too narrow.** 1.28 spreads would hold 8 in 10 if it were right. On the season's replayed mornings, engine only, one ESPN and one Sleeper league, matchup weeks 4 to 10 (43 mornings, both teams, 86 finals a league but only 14 different ones):

| Finals inside | 1.28 spreads | The width used |
|---|---|---|
| Daily league | 67% | 83% at 1.7 |
| Lock-in league | 57% | 84% at 2.4 |

Choosing the width on six weeks and checking it on the seventh, each week in turn, held 77% (daily) and 79% (lock-in). The lock-in finals come from the league's standings, because the weekly matchup points Sleeper sends show one of each player's games, and not always the one that counted. Fourteen finals are few, so the widths should be measured again later in the season.

Why it is too narrow, not tested here: rosters change during the week, and a player who misses one game is likelier to miss the next. In a lock-in league the seven weeks also split by team: the user's finished about half a spread over his projection, and his opponents half a spread under.

## Rejected
- **Every combination of who plays.** Five unsure players make 32 weeks to read. One player at a time answers the question Adam asked. Several at once is what the recalculation is for (ADR 0064).
- **The lowest and highest possible total.** They're so far apart that they say nothing.

## Consequences
- Nothing here is logged or graded, and no call changes.
- **The chance to win still uses the narrow spread,** so it is surer than it should be, most of all in a lock-in league. It is a logged, graded number, so changing it needs its own test.
- A lock-in week is worked out many times for one screen, so `week_value` remembers its answers. The slowest recalculation, with eight unsure players, went from 3.7 to 0.3 seconds.
