# ADR 0065: Players who are out count at their chance of playing

**Status:** Accepted · 2026-12-31 · builds on ADRs 0011 and 0063

## Decision
- **A game that is projected for a player listed out or suspended counts at the chance that he plays it,** by how many of his team's games in a row he has missed this season:

| Missed in a row | Chance |
|---|---|
| None or 1 | 60% |
| 2 or 3 | 45% |
| 4 or more, or no box score this season | 20% |

- **A game that isn't projected for him still counts for nothing.** Sleeper projects game by game, and leaves out the games it expects him to miss.
- **Where:** the weekly sheet (`facts/weekly.py`), so adds, drops, both teams' projected totals, the chance to win and player values, in every league.
- **In a lock-in league's projected totals, if he sits the rest of the week, the last game he played counts,** which is what we assume of the platform (`docs/reference/lock-in-rules.md`). Before, he got 0 once his next game had tipped.
- **Not in** lock or pass calls, rest of season adds, last night's "expected", or the 24% for day to day players, which stays as it is.

## Why
Adam asked for it on 2026-12-31: a player who is out shouldn't count as if he plays, and how long he is out should matter.

On 50 mornings, 2026-11-08 to 2026-12-27, Sleeper left 2,584 of 3,549 games of listed out players empty, and they played 4% of those. It projected the other 965, and the app counted them in full. They played 39% of those; healthy players play about 91%.

- **The test was written before looking.** Counting those games at November's 40% cut December's squared error by 60% (95% interval 37% to 82%) in ESPN scoring and 59% (36% to 82%) in Sleeper scoring, on 514 games. It also beat leaving the games out.
- **The three steps were found after that result.** November gave 59%, 46% and 21%, and December 53%, 30% and 21%. November's steps cut December's error about another 10%, with an interval that starts near zero. Past seasons point the same way: 43%, 20% and 9 to 10%, in both halves. So the order is solid, and the exact numbers less so.
- **Left out of that test:** 1,209 games of players under 15 minutes a game, 1,761 games of players with no box score this season, and 35 with no result to compare. The 20% for a player with no box score this season is a guess that he is like the other long absences.

**Then the daily run was replayed,** engine only, on this season's 44 saved mornings, with and without it. The projected totals got closer to the finals. The suggestions barely moved, and it doesn't show that they got better or worse:

| | Without | With |
|---|---|---|
| Typical miss on a team's final, daily league | 88.8 | 84.3 |
| Typical miss on a team's final, lock-in league | 47.5 | 46.3 |
| Adds suggested | 50 | 49 |
| Lead over the simple add rule, where they differ | +22.8 [1.9, 50.1], 20 adds | +21.4 [-6.5, 51.0], 19 adds |
| Add confidence (Brier, lower is better) | 0.200 | 0.204 |
| Lead of lock or pass over its simple rule, where they differ | +6.6, 15 calls | the same |
| Chance to win (Brier, 7 matchups) | 0.121 | 0.117 |

The misses are root mean squares over 86 forecasts a league, of only 14 different finals. The lock-in finals come from the league's standings: the weekly matchup points Sleeper sends show one of each player's games, and not always the one that counted.

## Rejected
- **One number, 40%, for everyone.** It passed too, but a player's first morning out and his tenth aren't alike.
- **Leaving out every game of a player who is out.** It throws away the 39% he plays, which is what a star coming back is worth.
- **ESPN's expected return dates.** The feed is public, but nothing saved them until now, so they can't be tested yet.

- **Lock or pass calls.** Tried in the replay, and no choice or result changed. They also count a last game he sits out as 0, unlike the weekly totals, and which is right isn't confirmed. A lower chance would lean on that 0 and say "lock" too often. Settle the rule first.

## Consequences
- The model says he plays or he doesn't, and scores as usual when he does. His first games back may be shorter.
- Games of one player are treated as independent. A player who sits Tuesday is likelier to sit Thursday, so the spread is a little too narrow.
