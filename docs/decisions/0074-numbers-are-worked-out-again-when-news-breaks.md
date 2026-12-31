# ADR 0074: Numbers are worked out again when a player's status or a lineup changes

**Status:** Accepted · 2026-12-31 · builds on ADRs 0005, 0063, 0065 and 0072

## Decision
- **What:** the 15-minute check (ADR 0072) also asks who is hurt and what every team's roster looks like now. When something that a league's numbers count has changed, it works that league out again and replaces the numbers in the saved report. The app shows "Updated at 4:16 PM" with what changed. No model is called, and no notification is sent.
- **Who is hurt comes from the NBA first.** Teams must report to the NBA, which publishes a PDF every 15 minutes. ESPN's player statuses stand behind it, for everyone the report doesn't list. The report is read by where each word sits on the page. A page that doesn't look as expected is refused whole, and the last report that could be read still counts.
- **What the NBA's report means:** Out is out of that game, whose chance to play becomes 0. Questionable, Doubtful and Probable are all day to day, as in the morning, because separate cuts failed their test (2026-12-31). Available clears a player ESPN still lists. Games after the ones he's ruled out of count as they do for any player who is out (ADR 0065).
- **What sets it off:** a changed status for a player on either team in the matchup, or suggested as an add; a player joining or leaving either of those teams; one of them moving to or from injured reserve; a player of the user's going on or off the bench, and in a lock-in league the opponent's too (in a daily one the forecast fills his slots itself); a suggested player taken by another team; and a player another team dropped. Anyone else's status only updates his label.
- **What changes:** the projected week, the chance to win and its range, moves, lock calls, rest of season adds, games left, the roster and labels. **What stays the morning's:** last night, the category standings, warnings, the cards, Claude's own add, and Claude's words, which the app marks as written that morning. A move Claude suggested stays while it can still be made.
- **The morning's calls are never edited (ADR 0005).** A new or different suggestion is logged before tip-off as a call of its own, with `agent_setup = "live"`, and graded apart: `fh report grades --live`. The chance to win is shown and not logged, so the morning's is still the one graded (as in ADR 0064).
- **After a game has started, a move is too late for it.** A starter benched or dropped after that keeps his place for the day, so its points still count, and a player added after it doesn't get them. A move counts as too late when a check had already seen the lineup after the start, or the start was more than half an hour ago.
- **It notices when the numbers are behind.** The saved screen carries a mark of the rosters it was worked out from. When another run has stored newer ones, or Claude's words were saved over an update, the next check works the league out again.
- **A game he's listed for is that game only.** A player listed for tomorrow and not for tonight plays tonight as usual. When neither the new report nor the last one can be read, no league is touched.
- **When it leaves a league alone:** there is no report from today, or its calls are on hold; every game in the week has started; another run is working (the check doesn't wait); the league's data fails the morning's check (ADR 0057); or a team in the matchup has a player the app doesn't know. One league failing never stops the others.
- **The job now gets the encryption key,** because ESPN's private leagues need Adam's login. It still doesn't get the Claude key.

## Why
Adam asked for the app to react to news during the day instead of at two fixed times, and doesn't want to pay for it (2026-12-31). On 220 of the NBA's reports, it had a change before ESPN in 25 of 29 updates that could be matched, typically by 6 minutes. (Left out: 13 more than four hours apart, and 19 with no match.)

## Cost
Nothing new to pay. Cloud Run bills at least a minute a start, so the check stays at about 97,000 of the 240,000 free CPU seconds a month. A season's box scores are about 8 MB from the database by New Year, so a copy is kept in the raw store and read from there until a run loads new ones (`pipeline/box_cache.py`). The PDF is saved only when it says something new.

## Rejected
- **X's API, or a paid news feed.** Adam doesn't want to pay for updates. Reading X's pages with a bot breaks its terms.
- **Listening all the time instead of asking.** It needs a server that is always on, and the NBA publishes only every 15 minutes.
- **Rebuilding the whole report.** Last night doesn't change during the day, and Claude's words cost money.
- **Editing the morning's call.** The record of what was said, and when, is the point of the registry.
- **ESPN's site injury list as the backup.** It lacked 24 players that ESPN's fantasy list marked on 2026-12-31, and agreed on 122 of the 123 players on both.

## Consequences
- Teammates' projections move only when Sleeper changes them, which the check doesn't load. A star ruled out lowers his own team's week at once, and his backup's rises the next morning.
- News can take up to 15 minutes to be published, and up to 15 more to be read.
- A player on the NBA's report who matches nobody by name and team is counted in the job's log. Most are two-way players no league can roster.
- **The NBA's terms don't mention the injury report.** Reading it for one person is a small risk. Settle it before friends use the app or it's sold. No report, and nothing from one, goes in this repository: the tests use made-up players.
