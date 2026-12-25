# ADR 0057: A league's calls are held when its data fails a check

**Status:** Accepted · 2026-12-25 · builds on ADRs 0005, 0011, 0022, 0048, 0052 and 0054

## Decision
- **Each league's data is checked before anything is logged** (`pipeline/preflight.py`). Its calls are held for the day when:
  - a player on either team in the matchup isn't matched to a known player, today or in a lineup already played this week;
  - the league scores something the app can't count;
  - no game is loaded for this matchup's week, though the schedule has later ones (without later ones the season is over);
  - too few of a team's expected players have a projection: under three quarters of them, and at least 4 missing;
  - the check itself breaks, or the week it reads can't be loaded. This one is retried like any other failure.
- **Held means** no moves, no lock-or-pass calls, no projected score or chance to win, and no saved daily sheet, so Claude is never called. The recap and the opponent's locks still ship.
- **The reason is shown** as the report's first card, the screen's first warning, and a line in the run's notification that counts leagues and names nobody. The run finishes as "warned", not failed.
- **Other leagues aren't affected.**
- **The weekly run makes the same checks on its own load.** It shares its keys with the daily run, so it could otherwise log what the daily run held back.
- **A few missing projections** don't hold anything. The run's details say how many.
- **Nothing is saved about a hold** except the card in the report. The `checkup` skill's `good_mornings` query reads it: a held league isn't a good morning.
- **A test sorts every kind of card into advice or not,** and fails if a report shows advice without its logged call.

## Why
A logged call can't be edited or taken back (ADR 0005). A call made from a roster with a player missing is wrong for good, and is graded as if the engine meant it. Saying nothing costs one morning.

The projection limit is a first guess. The share alone held a recorded ESPN league over 2 players out of 7, late in a week when few players have games left, so at least 4 must be missing.

## Rejected
- **Failing the whole run.** One league's bad data would cost every league its report.
- **Making the calls with a warning beside them.** The registry would still hold them.
- **Holding only the calls the bad data touches.** A missing player changes every lineup, and so every move and the forecast.
- **A table of holds.** The card already says it, and nothing else needs it.
- **Checking the snapshot's age again.** The scheduled runs already refuse to start without this morning's (ADR 0026).

## Consequences
- A platform adding a scoring rule we don't know holds that league every day until the rule is mapped.
- A new player nobody has linked holds a league until he is added to `identity/overrides.py`, if either team in the matchup has him.
- The two runs load the data minutes apart, so in rare cases one can hold what the other called.
