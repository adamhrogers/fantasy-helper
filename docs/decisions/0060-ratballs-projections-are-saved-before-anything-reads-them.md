# ADR 0060: RatBall's projections are saved daily before anything reads them

**Status:** Superseded by ADR 0062 the same day, before it saved anything · 2026-12-28 · builds on ADRs 0007, 0014, 0022 and 0023

## Decision
- **What:** RatBall's and DARKO's projections for every team in the user's ESPN leagues, once a day, from RatBall's MCP server (`https://ratball.ca/mcp`, tool `get_roster`). Not ESPN's, which we already load, and not free agents.
- **When:** last of all in the daily job, once the reports are out, the run is logged and the weekly run has been started. It can't delay, change or fail a report, and it has its own notification. It takes about a minute and a half, inside RatBall's limit of 30 requests a minute.
- **Raw only, for now.** The answers go to the private raw store as they came, one file a source and day (`ratball/ratball_rosters`, `ratball/darko_rosters`). Nothing loads or reads them yet: no table, report, call or number uses them. A missed day can't be recovered (ADR 0014), so saving comes first, as it did in M1.
- **Each answer is checked before it's saved:** the right team, some players, and the source we asked for. One source's numbers are never saved as another's.
- **Signing in** is OAuth with PKCE, on RatBall's own page, with `fh league ratball`. The app names itself with a public document, `oauth/ratball-client.json`, which RatBall reads from this repository's `main`. It holds no secret. Moving or renaming that file breaks every sign-in.
- **The refresh token is a login** (ADR 0007): encrypted in `platform_credentials`, bound to its user. RatBall may replace it each time it's used, so the new one is committed on its own before anything else happens.
- **Nobody is signed in by default.** Without a sign-in the step does nothing and says nothing. `fh league ratball --disconnect` is the off switch.

## Why
We use Sleeper's projections first and ESPN's second, without proof that the order is right. Comparing sources needs what each one said before the games, so every day not saved is lost.

RatBall's terms (September 2026) give a personal, non-commercial licence and bar copying "substantial parts of the Service without written permission". They don't mention saving data. Adam asked RatBall's owner on 2026-12-28 and chose to start while waiting, with the two leagues' teams only.

## Rejected
- **Asking RatBall live and saving nothing.** Accuracy could never be measured.
- **Every player.** No tool lists them. `get_player` gives RatBall's numbers only, one player at a time, without shots made and attempted, and it is a much larger copy.
- **Fetching in the morning snapshot job.** That job has no database, and so no leagues and no logins.
- **Fetching before the reports.** It would add a minute and a half to something that doesn't use it.
- **Loading into `projection_rows` now.** The rule is to test against a recorded answer first (CLAUDE.md, rule 4), and one can't be recorded until the app itself has signed in.

## Consequences
- **If RatBall says no:** disconnect, then delete the `ratball/` folder from the raw bucket.
- RatBall's numbers never go in this public repository, tests included. The tests use made-up answers in the shape seen on 2026-12-27; the recorded fixture, with names and numbers removed, comes with the loader.
- Showing friends these numbers, or selling anything with them in it, needs RatBall's permission first. DARKO is someone else's model, so that has to be asked about too.
- Only the points league's answers include shots made and attempted. The category league's have percentages only.
- A database restored from a backup may hold a refresh token that has since been replaced. Connect again.
