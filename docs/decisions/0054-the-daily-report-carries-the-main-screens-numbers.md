# ADR 0054: The daily report carries the numbers the main screen draws

**Status:** Accepted · 2026-12-24 · builds on ADR 0004 (code computes every number), 0026 (saved reports), 0033 (the recap) and 0048 (daily and weekly log the same calls); step 2 of the approved redesign

## Context

The redesigned app shows a graph, a win bar, photos, usual ranges and shaded category bars, one screen per league. The report held sentences. Some numbers were worked out and dropped (the opponent's games, a player's spread, the opponent's last night), and the graph and the chance to win came only from the weekly run, which finishes after the notification goes out.

## Decision

- **One typed object, saved with the report.** `domain/screens.py:LeagueScreen` holds everything one league's screen draws, for all three layouts (points, categories, lock-in). It is `ReportDocument.screen` and the nullable column `reports.screen` (migration 0011), so the API serves it with the same single query. The cards stay as they are, and today's app ignores the new field.
- **The daily run builds it**, from facts it has already loaded and calls it has already logged (`pipeline/league_screen.py`: no query, no model). The projection is `pipeline/weekly.py:week_forecast`, the one the weekly overview uses.
- **The chance to win is logged by whichever run comes first.** Both build the call in `pipeline/odds_calls.py` under the same key, `matchup_odds:{week}:{day}`, as for the streaming moves. There is still one a morning; it is now logged before the notification. The run that comes second shows the logged chance, projected totals and graph (saved in the call's `detail`), not its own fresher ones, so the number on the new screen is always the number graded. With no logged call (logging failed, or the first run came after the week's last tip) the screen shows the projected totals and no chance. Today's opponent card in a lock-in league is the exception: on a rerun it keeps its own fresh chance, because a lock tapped since then changes the count of starters it names (ADR 0037).
- **A usual range is one spread either side of the expected game**, the same line that makes a night a surprise, so a surprise is always marked above or below. *(Changed 2026-12-31 to 0.67 spreads, below.)*
- **A category's lean (its bar's length and shade) is its lead over the luck in it.** One game's spread in that category, over all the games both teams have counted, says how far apart two equal teams would typically be by now. A lead that big or bigger is a full bar. It is not a chance to win the category.
- **The category bars don't need a game last night.** After a night with no NBA games they stand as the last game day left them (`DailySheet.standings`); the recap still has nothing to tell.
- **Lockable games carry their points**, so the app can add up a score the moment a lock is tapped. That sum of saved points is the only arithmetic the app does. The chance to win still updates each morning.
- **Claude's words are saved apart** (why, the case against, confidence, the sentence per lock, the summary), as well as on the cards.
- **It can't cost a report.** A forecast, odds call or screen that fails is a warning, and the report ships without it. A saved screen that the running code can't read is dropped on the way out, and the app shows the cards.

## Rejected

- **Letting the app read the cards' `data`:** each card's data has its own untyped shape, and the missing numbers would still be missing.
- **A new endpoint that works the screen out when asked:** slower on every open, and it could show numbers that differ from the logged calls.
- **A separate table:** a second row to keep in step with the report and a join on the hot read, for something always read and replaced with it.
- **Typed columns, as stats have:** nothing queries inside a screen. It is a finished document, like the cards beside it.
- **Moving the notification after the weekly run:** it would make every morning later to fix one league's graph.
- **Shading by the raw or percentage lead:** 5 blocks is a big lead and 5 points is nothing, and a percentage calls every early block a landslide.

## Consequences

- A new field on `LeagueScreen` needs a default, so older saved screens still open.
- Backups taken before migration 0011 still restore (`storage/backup.py:COLUMNS_ADDED_AT`).
- Both teams are sorted by player ID before the week is projected, so an exact tie for a slot can't come out differently in the two runs. Weekly numbers change only in such a tie.
- The weekly run now usually reports one fewer newly logged call per league.

## Update, 2026-12-28: everyone who played has a usual range

The range was drawn only around what was expected going in, so a player listed out who played anyway had a score and no bar. `PlayerNight.usual` is now the middle of the range: the expected game when there was one, otherwise his typical game (`engine/recap.py:usual_game`), his season projection blended with his own games. `expected` still says what was expected, and a surprise still needs one. The only player without a range is one in his first game whom nobody projected, and the app says so in words. A screen saved before this has no `usual`, so the app falls back to `expected`.

**The real report is checked too.** The browser check on a pull request runs on made-up data, so it can't see a bad morning. After the daily run commits its reports, `pipeline/app_check.py` reads them back with the API's own query and looks for a player who played and has no range, a photo ESPN doesn't have, and a report the app can't draw. It warns the ops channel with counts and never fails the run or holds back the push. `fh report check` does the same on demand and prints names. It can't see the phone's own drawing. *Rejected:* signing in to the live app from GitHub, because it would put a real sign-in and league data in a public repo's workflow.

## Update, 2026-12-31: the usual range is the middle half of his games

One spread either side called about two nights in three normal, and Adam found it too wide to show who beat or missed his usual. The range is now 0.67 spreads either side (`engine/recap.py:USUAL_SPREADS`), about the middle half. Its middle is unchanged. A surprise is still one spread or more, so it is still always marked. This changes only the bar and its mark: no projection, call or chance to win uses it.

Measured on this season's games, for players with 10 or more games behind them. Points: the 3,313 games to 2026-12-27 of players expected to score 20 or more, ESPN scoring (Sleeper scoring within about a point). Categories: a standard nine-category index, 6,089 games to 2026-12-30.

| | Above | Normal | Below | Typical width |
|---|---|---|---|---|
| Points, one spread | 17% | 66% | 17% | 26 points |
| Points, 0.67 | 25% | 49% | 26% | 18 points |
| Categories, one spread | 18% | 66% | 16% | 6.1 |
| Categories, 0.67 | 25% | 48% | 27% | 4.1 |

The projections used can be edited after games. In the points check, leaving them out and using only his own average also gave 49% normal.

*Rejected:* the exact first and third quartiles of his own games. They came out about as wide (17 points, 45% normal) but ignore the projection, so they miss a changed role, and they mean little until he has played several games.

A screen saved before this keeps its wider numbers until the next daily run.
