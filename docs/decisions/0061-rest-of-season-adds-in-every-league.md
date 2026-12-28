# ADR 0061: Rest of season adds, in every league

**Status:** Accepted · 2026-12-28 · builds on ADRs 0005, 0011, 0033, 0048, 0054 and 0057

## Decision
- **A second question beside the week's plan.** The streaming plan asks who adds the most points this week. The new one asks who is the better player to own from here on, whatever this week's schedule says (`engine/season_value.py`).
- **The estimate, per game, in the league's own value** (fantasy points, or a categories league's index): his games this season, where a game 15 games ago counts half as much as his latest, plus his ESPN season projection counted as 4 games. A player ESPN doesn't project gets the average of its lowest fifth. With no ESPN projections loaded, nothing is suggested and the report says it couldn't be worked out.
- **Every free agent who can be judged is ranked. There is no shortlist.** The best one is set against my least valuable player, then the next best against the next, up to 3 moves. A drop must leave as many starting slots fillable as before.
- **Who can be judged, on both sides:** 3 games this season and one in the last 10 days. Free agents listed out or suspended are left out. The screen counts every free agent who has played this season and was left out, and says why. One of my players who can't be judged is never the suggested drop, nor is one on IR. In a lock-in league, neither is one whose game I locked this week, one this morning's call says to lock, or a starter whose last game of the week can still be locked.
- **A move needs a gap of 0.18 spreads** (2 points a game when the typical player's games vary by 11). **We show half the gap,** because about half has lasted. The chance shown treats that half as off by 0.7 spreads.
- **In every league:** daily points, lock-in and categories. A categories league shows which categories the add helps and costs, not a number.
- **Each move is a registry call** (`CallType.ADD_DROP`) before the next tip, one per league, morning, add and drop. Its baseline adds the free agent with the best season average for the same drop. Its window runs to the season's last game.
- **Its own card kind and screen section.** Claude's report treats every `move` card as the week's plan, so these are `season_move` cards, and Claude doesn't see them yet.
- **Not in the season's first 21 days,** nor on a day with no game left in the matchup (nothing to log it before), nor while a league's calls are held.

## Why
The week's plan ranks by points left this week, tries only the 40 free agents with the most, and suggests nothing at all in lock-in and categories leagues. A player who is simply better from here on is never named in a week with few games. The case that started this was Collin Murray-Boyles, who scored 63 and 66 in back to back games in December 2026.

The numbers come from past box scores in ESPN scoring. They were picked on the 2014-15 to 2020-21 seasons and checked on 2021-22 to 2025-26, with last season's average standing in for the projection:

| | Picked on | Checked on |
|---|---|---|
| Prediction error, season average | 5.05 | 5.48 |
| Prediction error, this estimate | 4.94 | 5.28 |
| Real gain a game of moves with a gap of 2 or more | +1.42 | +3.56 |
| How often the add was the better player | 57% | 65% |

- The estimated gaps averaged 4.56 and 4.38, so 31% and 81% lasted. Half is a round number between them. By size, gaps of 2 to 3 gave +1.1 and gaps over 7 gave +5.0.
- The real gain was positive in 11 of 12 seasons.
- **Left out of the error test:** 41,460 of 230,221 player games, for players with no season before. Also players with under 3 games played, under 5 left, or under 12 minutes a game.
- **Left out of the move test:** 18 dates in 2020 with fewer than 150 players active (the season break).

**Then this season's saved mornings.** The daily run was replayed, engine only, on the 44 of 53 mornings since 2026-11-06 with complete files (the other 9 have no league data or no morning files). The first replay found a wrong assumption: **Sleeper's season "projection" is the player's average so far.** By 2026-11-26 the two differed by 0.08 points a game on average, against 5.5 for ESPN's. So nothing pulled a hot start back, and in the daily points league the moves were worth nothing. Three fixes were compared on every player with 3 games before and after each morning, split into two halves by player:

| Projection used (error in points a game, daily points league) | Half 1 | Half 2 |
|---|---|---|
| None, which is what Sleeper's gave | 5.76 | 6.01 |
| ESPN's | 5.49 | 5.85 |
| ESPN's, and Sleeper's games this week for the rest | 5.48 | 5.83 |
| ESPN's, and a fringe player's for the rest (chosen) | 5.33 | 5.73 |

The order was the same in the other two leagues. The half-life of 15 and weight of 4 picked on past seasons also had the lowest error here among those tried.

What the moves gave, counting each add and drop once from the first morning it was shown, until 2026-12-27:

| League | Pairs | Shown | Real | Add was better | Best season average instead | Real, before the fix |
|---|---|---|---|---|---|---|
| Daily points | 31 | +2.1 | +1.3 | 55% | +1.3 | 0.0 |
| Lock-in (average game) | 15 | +1.8 | +2.7 | 73% | +1.0 | +0.9 |
| Categories (index) | 32 | +0.6 | +1.3 | 69% | +1.1 | +1.0 |

- Left out: 5, 3 and 13 pairs where either player has fewer than 3 games since.
- **This isn't proof.** The pairs share players, the fix was chosen on these same mornings, and the lead over the simple rule could be luck.
- **Murray-Boyles** would have been named on 2026-12-19 in the categories league only. In the points leagues one 63 moved his estimate to about 27, and other free agents ranked higher. The second big game would have made him a clear add, for anyone who still had him free. Knowing why he broke out is a job for Claude's own picks, not this.

## Rejected
- **Changing the weekly plan to look further ahead.** It answers a real question, and its calls are graded on the week.
- **The app's usual blend** (every game equal, projection worth 10). For players on a hot run its error was 7.18, against 6.35.
- **Showing the whole gap.** It would promise about twice what past moves gave.
- **One call a week for a move.** The registry keeps the first, so by Thursday the card would show Monday's numbers.
- **Ranking by Sleeper's projections for this week's games.** Its picks did better in a random-roster test this season, but its error was higher, and one season isn't enough to choose it. Worth testing again.
- **Letting Claude pick among them now.** It comes with the agent's own picks, graded beside these.

## Consequences
- **Nobody grades these calls yet.** They run to the season's end, so the scoreboard has to score them while they are open. The row holds everything that needs.
- **Categories weren't tested on past seasons.** Those box scores have no rebounds or assists. The app says so on each categories move.
- **The past seasons were tested on random rosters in one scoring system,** with a stand-in for the projection. This season's replay covers real rosters, but only 6 weeks.
- **Other places still use Sleeper's season "projection"** as the fallback for a game with no projection of its own (`facts/projections.py`, `facts/lock_in.py`). That needs its own fix.
- **The two lists can disagree:** the week's plan may drop a player this one would keep.
- The same move is logged every morning it holds, so a grade must count each add and drop once.
- It reasons from numbers only. It doesn't know why a player broke out or when a teammate returns.
