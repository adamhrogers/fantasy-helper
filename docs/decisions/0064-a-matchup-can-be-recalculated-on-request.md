# ADR 0064: A matchup can be recalculated on request

**Status:** Accepted · 2026-12-31 · builds on ADRs 0020, 0034, 0037 and 0054

## Decision
The user can ask for the chance to win again, after tapping locks or without games they say a player will miss.

- **The daily run saves the week it worked from** beside its report, in `reports.saved_week`: both teams' players, with each game's expected points, spread and chance of playing, and the league's rules. Only when the morning showed a chance to win, so a league on hold, or one with a day's lineup missing, has nothing to recalculate.
- **`POST /v1/recalculate` runs the morning's own forecast on that week** (`pipeline/what_if.py` calls `week_forecast`), with two changes. Locks are read from what the user has tapped, for both teams. A missed game gets no chance of playing, so the next player in line takes the slot.
- **It answers with both results,** before and after, and every player with a game left on either team.
- **It saves nothing.** The registry keeps the morning's chance, and that is the one graded. The screen says what the report had beside any recalculated number.
- **The button shows only while a change isn't counted,** and is off while one runs. The server also stops at 20 a minute for each user.

## Why
- It is the same code on the same inputs, so a changed number is only ever caused by what the user changed.
- Loading the week again would read the whole season's box scores and projections on each tap. The saved week needs a few small queries and under half a second of work.
- No model is called and no outside service is asked, so it costs nothing to run.

## Rejected
- **Doing the sums on the phone:** a second copy of the engine in another language, which would drift (DESIGN.md: the app computes nothing the server could).
- **Loading today's data on each request:** slower, and the number would move for reasons the user didn't cause.
- **Logging a recalculation as a call:** an imagined lineup can't be graded.
- **Saving who won't play:** it would be an opinion that changes the report's advice, which belongs with takes.

## Consequences
- Tonight's scores and news since the report aren't in a recalculation. They come with the next one.
- `WeeklySheet`, `WeekPlayer` and what they hold are read back from storage, so a new field needs a default. A week this version can't read is refused, never guessed.
- When the morning's run repeats, the screen keeps the chance logged first (ADR 0054) but the saved week is the newer one. The app then says what the newer numbers give without the changes. A lock tapped between the two runs is in the saved week, so it doesn't bring up the button by itself.
- Categories leagues have no chance to win yet, so nothing to recalculate.
- The limit is kept in memory, so each running copy of the API counts on its own.
