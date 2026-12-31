# ADR 0069: A lock-in week's final comes from Sleeper's standings

**Status:** Accepted · 2026-12-31 · builds on ADRs 0022, 0033 and 0037

## Decision
- **Each ingest saves every Sleeper team's season points** through the last scored week (`standings`, one row per team and week). A week's final is a team's points after the week less those after the week before (`league_data.weekly_finals`).
- **Only when it's clear which weeks the points cover.** The league and its rosters are two requests, so the totals are saved only when the league's wins, losses and ties add up to its last scored week (allowing for byes). A week without both saves, or where no team gained anything, has no final.
- **Sleeper's score is never shown during a lock-in week,** in the report or to Claude. After the week, the final from the standings is shown, and the end-of-week check (ADR 0037) compares our count with it.
- **`standings` is backed up.** Sleeper sends only the current totals, so a past week can't be fetched again.

## Why
In a lock-in league, `/league/<id>/matchups/<week>` gives one of each player's games, and which one changes from request to request, even for weeks that ended long ago. Measured on 2026-12-31:

- 40 requests sent together for one finished week gave about 20 different answers. A 60 second cache on Sleeper's side hides this from a quick refetch.
- Of 3,610 saved team totals for finished weeks 4 to 10, 70 equalled the final from the standings, and the right winner showed 79% of the time.
- The standings' weekly differences matched the opponent's points against and the win or loss for all 70 team-weeks.

So the report could show the wrong winner, and the end-of-week check could blame a lock nobody missed. The cause inside Sleeper isn't known. Whether leagues that aren't lock-in have it too wasn't tested.

## Rejected
- **Asking several times and taking the most common answer.** The most common answer was usually wrong too.
- **Waiting for Sleeper to fix it.** The standings are right today, and stay right if the endpoint is fixed.
- **Working finals out from the saved raw files on every run.** Slow, and the cloud jobs don't read them for anything else.

## Consequences
- The first week with a final is the first full week after this is deployed: it needs a save from the week before.
- If Sleeper hasn't scored the week by Monday's run, that report shows no final and makes no check.
- The playoffs aren't tested. If the standings stop counting then, there is no final.
- The daily box score check (`pipeline/reconcile.py`) still reads the matchup points. It asks whether each number is one of the player's games that week, so it checks box scores and scoring, never which game counted.
