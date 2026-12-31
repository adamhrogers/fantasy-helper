# ADR 0070: The chance to win is widened by how far finals really land

**Status:** Accepted · 2026-12-31 · chosen by Adam · changes ADR 0066's widths, builds on ADRs 0037, 0054, 0064 and 0069

## Decision
- **A matchup's spread is multiplied by one number for the league, the widening.** The spread still comes from each game's ups and downs and who may not play. The projected totals don't change.
- **It starts at 1.3 in a daily league and 2.0 in a lock-in league,** and counts as 35 finished matchups. Each matchup that finishes in the league then moves it: `spread_widening` averages, in variance, the start and every matchup's squared miss over the variance forecast for it.
- **Every matchup in the league counts, not only the user's.** The daily run saves each team's projected total and the games' own variance (`team_forecasts`, one row a team a morning). That is about five finals a week instead of one. A held league saves none that day.
- **A matchup needs at least four saved mornings to count.** Near the end of a week little is left to play and the spread is tiny, so one surprise would outweigh whole weeks. In the replay, a week with one saved morning moved the daily league from 1.30 to 1.39 by itself.
- **The chance to win, the ± beside each total and the range of finals (ADR 0066) all use the widened spread.** So the range is now 1.28 spreads, what a normal gives for 8 in 10, and its own widths of 1.7 and 2.4 are gone.
- **Only mornings before today count.** The saved week carries the number, so a recalculation (ADR 0064) uses the morning's.
- **Sleeper finals come from its standings** (`weekly_finals`, ADR 0069), never from the points on its matchups. ESPN's come from its matchups.

## Why
Adam noticed that the chance to win is too sure. On 430 replayed forecasts of 70 finished matchups, every team in one daily and one lock-in league, weeks 4 to 10 (fantasy-lab, `docs/win-chance.md`), margins missed by 1.32 spreads in the daily league, 95% interval 1.05 to 1.59, and 2.17 in the lock-in league, 1.67 to 2.64. It should be 1.

- **A single game's spread is right** when he plays. What is missing: players counted as sure to play sat 7% of the time, and lineups change during the week.
- **Not proven:** the mark set beforehand was a lower log loss with an interval clear of zero, and it wasn't met (-0.054, -0.135 to 0.017). It was lower in both leagues. Final margins, a check added afterwards, do favor widening, clearly in the lock-in league only.
- **2.0, not 2.17, in a lock-in league:** it was 1.8 on the first day of the week, before any lock, and the replay knew of no locks.
- Adam didn't want a hard-coded number, so it moves with the league's own weeks.

## Rejected
- **Lowering a lock-in team's projection too,** and **an error shared by the whole team.** Neither beat the one number.
- **Learning from the user's matchups alone.** One final a week would take most of a season to mean anything.
- **Starting from nothing.** Five finals can say 1 or 3 by luck.

## Consequences
- Calls logged before this keep their numbers. The grades mix both until the old weeks are few.
- The first week that counts is the first to finish after the deploy, from the mornings saved in it.
- On the day of the deploy, a report built before it has no widening saved, so its recalculation keeps the narrow spread and shows a narrower range. The next morning's is right.
- A new league format would need its own start.
