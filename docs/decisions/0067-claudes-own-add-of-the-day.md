# ADR 0067: Claude's own add of the day, graded beside the numbers'

**Status:** Accepted, switched off · 2026-12-31 · builds on ADRs 0004, 0005, 0033, 0052, 0054, 0057 and 0058

## Decision
- **One question a league each morning:** of these free agents, who is the one to add today? What counts is the total he scores over the next 7 days, today included. A game he misses counts as 0. It is the question the two paid tests asked.
- **Off until Adam approves the cost.** `fh run daily --picks` or `FH_DAILY_PICKS` turns it on. It is false by default and in the deploy. `--ai` doesn't bring it along. Turning it on and off: [ai-reports.md](../runbooks/ai-reports.md).
- **Who is offered: up to 12.** The 8 with the most projected value over the 7 days, then the best 4 of the rest over the last 7 days (2 games or more). They are listed by name, and nothing tells Claude how the numbers rank them.
- **Who can't be offered:** a free agent who hasn't played this season, is listed out or suspended, has no game in those days, or has no link to the league's site. The last three are counted on the screen, and the screen says that only players who have played this season count.
- **What Claude sees for each one:** status, projection by day, season average, last 6 team games, teammates of 20 minutes or more who are out or doubtful, and his 3 newest news notes (600 characters each). Plus four patterns from box scores of past seasons, in words. Every fact has an id.
- **Claude picks before it hears the user's takes.** The question says nothing about them, and a test fails if these modules mention them. Otherwise the scoreboard would compare Adam with an echo.
- **Four checks in code, and no rewrite.** The pick is one of the players offered. Every reason, and the case against, names a real fact. Every number typed is somewhere in the question. Nobody is named who isn't in it. A failed answer means no pick that morning and a warning that says which check.
- **A number that is in the question but not in the facts the reason names is counted, not refused.** It happened 7 times in the first test's 30 answers and never in the second's 54.
- **Both picks are one registry call** (`CallType.ADD_DROP`, key `ai:pick:<date>:add`), logged before the next tip. The baseline is the numbers' pick: the most projected of the same players. The row keeps everyone who was offered with projection, games and status, so other simple rules can be scored later.
- **A rerun never pays twice.** It finds the logged pick and shows it again.
- **Its own section in the app,** "Claude's own add": the pick, what the numbers alone say, and on tap the reasons, the case against and the facts behind them. It isn't on the HTML page.
- **It runs last,** after the engine's report and Claude's words are saved. It shares the morning's $1 limit with the words, has 5 minutes, and can't fail a report.

## Why
Adam wants reasoning beyond the numbers, both opinions shown, and a record of who was right (2026-12-27). The paid tests asked this question on 74 past mornings of this season:

| Over 7 days, points a decision | Lead | Likely range |
|---|---|---|
| Claude over the numbers | +5.3 | -5.0 to 14.6 |
| A free rule, "most projected who isn't day to day", over the numbers | +4.5 | not worked out |
| Claude over that free rule | +0.7 | -9.4 to 10.6 |

So Claude is promising and unproven, and a free rule did almost as well. More tests on the same mornings can't settle it. Picks logged live before tip-off can. No answer in either test broke the first three checks.

It costs about 3.4 cents a pick, so about 10 cents a morning for three leagues, or $3 a month.

**News and numbers.** ADR 0058 says news is never a source of numbers. That still holds for anything the app computes. Claude may repeat a number from a note it names, and the app shows the dated note under the reason.

## Rejected
- **Letting Claude choose among every free agent.** Most have no case, and it would cost several times more. The 4 by recent form are there so the numbers don't choose the whole list.
- **The writer's rule that Claude types no numbers at all** (ADR 0052). Reasons about minutes and streaks need them, and the check on numbers held in both tests.
- **A rewrite after a failed check.** It doubles the cost of the worst mornings and teaches us less than counting the failures.
- **Suggesting who to drop.** The tests didn't ask it, and the week's plan and the rest of season list already do.
- **Showing Claude the engine's pick.** Agreement would mean nothing.
- **A fifth pattern from the lab, on repeat injuries.** It comes from injury reports whose terms are unsettled, and this repo is public.

## Consequences
- **Nothing grades these picks yet.** The scoreboard is the next piece. The rows hold what it needs.
- **Categories leagues are untested.** The pick is the most total value, not the best fit for the team's weak categories, and the app says so.
- **The numbers' pick here isn't the engine's plan.** It uses Sleeper's projections as they come, as the tests did, and looks 7 days ahead whatever the matchup. The three lists on a screen can name three players.
- **A day to day player keeps his full projection here,** as in the tests. If the week's plan starts marking them down, this should follow, with a new rules version.
- **The attempts table needs a morning's fact sheet,** so a pick's row points at the daily one. Its `sheet_hash` is the hash of the question itself.
- The words and the pick don't know about each other. Claude's summary may praise one player and its own add be another.
