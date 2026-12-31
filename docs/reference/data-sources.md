# Data source facts (learned the hard way, M1 spike)

**Read this when** you touch `adapters/`, ingest or the raw snapshots. It was §5 of `session-handoff.md` until 2026-11-23.

Full write-up: `docs/spikes/m1-data-sources.md`.

**ESPN** (unofficial; base `https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{2027}`):
- **Public, no login:**
  - `…/segments/0/leaguedefaults/3?view=kona_player_info` with an `x-fantasy-filter` header: players, ownership, injury status, and **season** projections (`statSourceId 1`, split 0: `stats` totals with stat 42 = GP, `averageStats` per game). Projects only about 350 of 1,100 players. The filter `filterStatsForTopScoringPeriodIds {value:N, additionalValue:["002027","102027"]}` trims payloads; per-game actuals are `statSourceId 0, statSplitTypeId 5`.
  - `?view=proTeamSchedules_wl`: the schedule. Tips are UTC; **scoring period 1 = opening night, 2026-10-20**.
- **Matchup weeks:** ESPN plays the All-Star break's two weeks as **one matchup**, Sleeper as two. For 2026-27 ESPN's matchup 18 is February 15 to 28 (scoring days 119 to 132), so its later matchups are one below Sleeper's week. ESPN publishes this without a login: `?view=chui_default_platformsettings`, `segments[0].periodTypes`, the one named "Weekly" (1.4 MB, so it isn't fetched daily). `domain/calendar.espn_calendar` works it out from the schedule instead, and agreed with ESPN for 2025-26 and 2026-27 (2026-12-25). Per-game projections are always looked up by Sleeper's week.
- **No per-day projections anywhere**, in league context or with projection filters. Per-game projections come from Sleeper.
- **League (cookies `espn_s2` and `SWID`):** views `mSettings+mStatus`, `mTeam+mRoster`, `mMatchupScore+mScoreboard`. Transactions: `mTransactions2` **one scoring period at a time with a type filter**, since the unfiltered view returns only recent lineup moves.
- **Accepted trades have no items**: they're on the proposal (`relatedTransactionId`), and **ESPN shows proposals only to the teams involved**. 6 of 10 trades resolve (all involving team 13). For every league trade, use the **activity feed**: `…/communication/?view=kona_league_communication`, topic `ACTIVITY_TRANSACTIONS`, message type 244 (ADR 0019, built in P9).
- **Code tables** (from `espn-api`, ADR 0016):
  - stat IDs: 0 PTS, 1 BLK, 2 STL, 3 AST, 6 REB, 11 TO, 13 FGM, 14 FGA, 15 FTM, 16 FTA, 17 3PM, 18 3PA, 19 FG%, 20 FT%, 42 GP
  - slots: 0–4 positions, 5 G, 6 F, 11 UTIL, 12 BENCH, 13 IR
  - team IDs 1–30 → standard codes; the schedule's abbreviations differ (GS, NO, NY, SA, UTAH, WSH)
- Transaction IDs are UUIDs (the redactor pseudonymizes them consistently). Add limits are a per-day rate when `matchupLimitPerScoringPeriod` is set, counting only days with an NBA game, rounded. ESPN sends no per-week number, so this comes from every team's `matchupAcquisitionTotals` for weeks 1 to 9 (2026-12-25): the most any team made was 3 in the weeks with a day off (3, 6 and 8) and 4 in full weeks.
- **Injury list (public, no login, undocumented; first read 2026-12-31):** `https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries`. One answer, about 1.3 MB, by team: 116 players on 2026-12-31, 86 out and 30 day to day, all with `details.returnDate`, the date ESPN expects him back. Also the body part and RotoWire's comment. The athlete has no `id` field: it's in his `links`. Saved twice a day under `espn/injuries` since then, and read by nothing yet.
- **Statuses during the day (ADR 0074):** the `players_projections` address cut to the 500 most owned players and no stats: about 0.9 MB, 115 KB compressed. It marks more players than the injury list above.
- **Player news (public, no login; tested 2026-12-25, ADR 0058):** `https://site.api.espn.com/apis/fantasy/v2/games/fba/news/players?playerId=<id>&limit=50`. One player a request (without `playerId` it answers 500), newest first, 50 items at most, about 195 KB. `type` is `Rotowire` (the notes: `headline`, and `story` for the body), `Media` (video clips) or `Story` (columns). A note's id belongs to one player. **`lastNewsDate` in `kona_player_info` is the newest RotoWire note's `published`,** to the second.

**Sleeper** (official `/v1` plus undocumented `api.sleeper.com/projections`):
- `/v1/state/nba` (season "2026", week). `/v1/players/nba`: **at most once a day** (Sleeper's request). **`espn_id`/`yahoo_id` are empty for every NBA player**, but `birth_date` is filled for 1,841 of 1,852 active players.
- **`/v1/league/<id>/matchups/<week>` can't be trusted in a lock-in league:** `points` and `players_points` use one of each player's games, and which one changes from request to request, even for old weeks. A final is the weekly change in `fpts` in `/rosters` (ADR 0069).
- **ESPN birth dates** come from ESPN's public sports API, not Fantasy: `https://sports.core.api.espn.com/v3/sports/basketball/nba/athletes?limit=20000&active=true` (757 athletes, 749 with `dateOfBirth`; same IDs as ESPN Fantasy; it covers every projected and every rostered ESPN player). It's the `espn/athletes` morning snapshot.
- Projections are **RotoWire's**:
  - `projections/nba/2026` holds season **per-game averages** (`gp: 1`)
  - `projections/nba/2026/{week}` holds **one row per game** with a date; an **empty `stats` row means not expected to play** (kept as 0 games)
- League: `/league/{id}`, `/users` (display and team names: redact), `/rosters` (`starters` align with non-BN `roster_positions`; `reserve` = IR; `taxi` excluded; only ever the lineup as it is now, and a copy can be ten minutes old unless the address is new: `fetch_rosters(asked_at=…)`, ADR 0072), `/matchups/{week}` (only weekly points per player; **no lock-in data**, so locks come from the app's "I locked" tap, for the user's players and the opponent's: ADR 0034, 0037), `/transactions/{week}`.

**NBA injury report** (public, no login; first read 2026-12-31, ADR 0074):
- `https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-12-31_04_15PM.pdf`: the day and the time in Eastern, every 15 minutes, a little late now and then. One that isn't there answers 403 or 404.
- Each row belongs to the team, matchup and day named above it, sometimes on the page before. A reason can run on to the next line. A team that hasn't reported says "NOT YET SUBMITTED". Teams stay on it after their game has started.
- `pypdf`'s layout mode mixes up names. `adapters/nba/injury_report.py` reads each word by its place on the page, and gave the same rows as `pdftotext` on 220 reports (18,163 rows).
- **Never commit a report or anything from one.** This repository is public.

**RatBall's daily file** (address in `FH_RATBALL_FILE_URL`, **never written in this repository**; no login; first read 2026-12-28, ADR 0062):
- One CSV, about 112 KB, 1,002 rows: 516 players from `RatBall` and 486 from `DARKO` (`source`), with `as_of`, `player_id` (the **NBA's own ID**, which the app doesn't store yet), `name`, `team`, and `MIN` through `FTA` per game.
- **RatBall's numbers are the average over the rest of the season. DARKO's are for the next game.** Never compare one with the other. `games_left` is filled for RatBall only.
- **Don't collect in bulk through RatBall's MCP server:** its owner asked for this file to be used instead. `robots.txt` bars `/players/api/` and `/players/data/`.
- Never commit its numbers. Wherever they're shown, link to RatBall (`https://ratball.ca`) and DARKO (`https://darko.app`).
