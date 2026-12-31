# ADR 0041: How the engine's saved calls are scored

**Status:** Accepted · 2026-11-29 · builds on ADR 0004 (code computes), 0005 (append-only evidence), 0022 (one box score for every league) and 0034 (locks come from the user)

The scoring rules were written before any call was scored, so the results couldn't shape them. A change after the first results goes in a dated Update that says what had been seen by then. Numbers 0038 to 0040 are left for M4's first step.

**Update, 2026-11-30 (M4 A6, ADR 0046): the AI's calls.** No call had been scored for an AI setup yet. Each move the AI keeps is its own row, under the key `ai:{setup}:{report date}:{engine key}`, beside the engine's row for the same move. The grader scores one producer per pass: the engine's pass reads only keys without the `ai:` prefix, and an AI setup's pass only `ai:` keys naming that setup (`grade_calls` takes the setup as `agent_setup`; `fh report grades` still grades only the engine). Within a pass the headline rules below are unchanged and read the engine key inside the AI key, so the report date is ignored: an AI setup's move counts once a week, by its first row, however many daily reports kept it. An `ai:` key that can't be read is its own headline call, as any unreadable key is. An AI and an engine result are compared side by side, never added together.

**Update, 2026-12-25: ESPN's two-week All-Star matchup.** No call from it exists yet. A streaming key's week is the calendar week, while `detail.week` stays the matchup. They differ only from the second week of that matchup on. So a move suggested again in the second week is its own call and headline, with its own numbers, instead of the first week's row coming back.

**Update, 2026-12-31 (ADR 0075): Sleeper's odds.** A Sleeper matchup's winner now comes from the finals in the league's standings, so its odds can be scored from week 11. No Sleeper odds had been scored before this.

## Decision

**What the score answers:** did the engine's call do better than the simple choice saved with it? Three other questions are kept apart from that one: whether the saved confidence was right, whether the user followed the call (not measured here), and whether the app helps anyone (a score can't show that).

**Scores are worked out when asked for, and nothing is saved.** A private, read-only command, `fh report grades`, prints them. It makes no model call. Grades saved in their own append-only table (ADR 0005) come later, in M6.

**New streaming calls save three lineups in `detail.lineups`:** `no_move`, `engine` and `baseline`. Each one lists the dates each player would start, worked out when the call is made.
- The moves are replayed in order (`engine/stream_lineups.py`), so each one starts from the roster the earlier moves leave.
- The baseline move drops the same player as the engine's move. `baseline` is null when there's no baseline player, when an earlier move already added him, or when he's already on the roster.
- The lineups are evidence, so the report card leaves them out.

### Every call
- **Which calls:** the `engine` producer's non-shadow calls of these three types.
- **Headline calls and repeats:** only headline calls count in the results. Repeats are counted on their own line and never scored, so one decision can't count twice.
  - Lock or pass: every call is a headline call, because its key already allows one for each league, player and game.
  - Streaming: the first saved call for each league, week and added player, as the key names them. The same add with a different drop is a repeat.
  - Matchup odds: the first saved call for each league and week, on any platform.
  - "First" means the earliest `created_at`, and a tie goes to the key that sorts first. If the headline call can't be graded, a repeat never takes its place, because then the data we happen to have would choose the call.
  - A key can be read only if every part of it is valid. That includes the date in an odds key, which must be a real date written as YYYY-MM-DD, even though it isn't used for grouping. A week in a key must be 1 or higher, use only the digits 0–9 and not start with 0.
  - A call whose key can't be read is a headline call. Neither of its results can be scored and its choices count as not known, so one decision still can't count twice.
- **Lift and confidence are separate results.** Each headline call gets one of each, and each one is scored, waiting or can't be graded.
  - Both are waiting until the call's window closes (`now >= outcome_window.end`). `now` is read once per run. After that, only odds can still be waiting (see below).
  - **Each result needs its call's key and saved week (`detail.week`), plus only what its call type lists below.** The key says which decision it is, and the week says which league-week it belongs to. The saved week can be read only if it's a whole number, 1 or higher. Neither is ever guessed or filled in from somewhere else. A result can't be graded only if something it needs is missing or fails a check. Nothing else rules a call out.
  - The checks run in the order listed, and the first one that fails is the only reason counted. If a saved field the result needs is missing or can't be read, the reason is "unreadable call", and that check comes first. The one exception is a streaming call saved without the `lineups` key: its reason is always "no saved lineups". If `lineups` is there but can't be read, the call is unreadable. A null `baseline` inside it is a valid value.
- **Lift** is the result of the engine's choice minus the result of the baseline choice (odds use a formula instead). If both made the same choice, lift is 0. Besides the key and week, that needs only the two saved choices, so no other check applies.
- **Confidence** is checked against `y`: 1 if the event the call type names below happened, 0 if it didn't. `confidence` is used exactly as saved.
- **Points** come from our own box scores and the rules version saved with the call (`settings_version`), never from platform points. If a result needs points and that rules version doesn't exist or can't be read, the reason is "missing rules". If it can be read but isn't for a points league, the reason is "not a points league", checked right after "missing rules". A result that doesn't need points isn't affected.
- **Player IDs:** an ID is checked only if the result needs that player's box scores. If it's no longer in `players`, the reason is "missing player". It's never treated as a missing row, and a match is never guessed.
- **Missing rows:** a `played=False` row is a box score: the player sat out and scored 0. A missing row doesn't prove that. In the main result, a needed row that's missing means "missing box score". This is always the last check.
- **More than one row on a date:** box scores are stored by player and game, so a player can have several rows on one date. Where a rule below matches a row by date, his points are the total from the rows he played. He sat out only if he played in none of them. The order of the rows never matters.
- **Missing rows as 0:** those calls could mostly be sat-out games, so leaving them out could skew the result. A second result treats each missing row as a sat-out game, starting 48 hours after its call's `outcome_window.end`. It changes only "missing box score", and it includes everything scored in the main result. It's shown for lock or pass and streaming when it adds at least one lift or confidence result.
- **Equal values:** two totals within 1e-9 of each other are equal, and an average within 1e-9 of 0 is 0. This covers confidence events and the signs below. The replay's own lock rule stays exactly as the engine has it.

### Lock or pass
- **Choices:** `claim.moves[0].action` and `baseline_call.moves[0].action`. They differ when the actions differ.
- **Games:** the call's key gives the current game, and its row is found by that game ID, never by date. Later games are the saved `upcoming` forecasts, in `tip_utc` order, each matched to a box score by player and saved date. If two of them share a date, they can't be told apart that way, so confidence, and lift when the choices differ, are an "unreadable call", even if the replay would lock an earlier game.
- **Points:** LOCK gets the current game's points, worked out again from its box score. PASS gets the result of one replay, and both choices use that replay.
- **The replay:** `continuation_values` is worked out from the saved forecasts. Going through the later games in order, it locks the first one whose points are at least the value of continuing after it (`x >= V(k+1)`), or the last one if it gets that far. A game the player sat out can't be locked, so the replay moves on. If that's the last game, the result is 0. A missing row counted as 0 works the same way.
- **Confidence event:** for LOCK, waiting scored no more than the current game. For PASS, waiting scored more.
- **What's needed:** confidence, and lift when the choices differ, need everything below. The checks run in this order:
  1. **Replay mismatch:** `value_of_waiting`, worked out again from the saved forecasts, is more than 0.05 from the saved value. The saved forecasts are rounded, so a small gap is expected. With a bigger one, the replay can't be trusted to match the engine's rule, and the summary shows a warning.
  2. **Missing rules**, then **not a points league**.
  3. **Missing player:** the call's player.
  4. **No current game score:** the current game has no `played=True` row for him. The call was made from a real score, so this is never counted as 0, even in the second result.
  5. **Schedule changed:** he has a box score, played or not, on a date that isn't in `upcoming`. This covers dates after `latest_game_date` through the week's last day, which is the day before `outcome_window.end`'s Eastern date. It also covers the current game's row being on any date other than `latest_game_date`. It applies to the second result too.
  6. **Missing box score:** the replay reaches a later game that has no row. Games after the one it locks aren't needed.

### Streaming
- **Choices:** the saved `engine` and `baseline` lineups. They differ when their player-days differ. Without saved `lineups`, or with a null `baseline`, the two choices aren't both known, so they count as neither the same nor different.
- **Points:** only the player-days that differ between the two lineups are added up, because shared ones cancel out. Every started game counts, because streaming calls are never made for lock-in leagues.
- **Two comparisons:** lift compares `engine` with `baseline`, and confidence compares `engine` with `no_move`. Each needs rows, rules and players only for its own differing player-days. One can need a missing row that the other doesn't.
- **Confidence event:** the engine's lineup scored strictly more than **no move**. Equal totals, including identical lineups, mean it didn't happen. Identical lineups need no rows, rules or players. The saved confidence roughly estimates this event. It isn't the chance of beating the baseline.
- **The checks run in this order:**
  1. **No saved lineups:** the call was saved without the `lineups` key. No reliable way to rebuild them was found.
  2. **No baseline** (lift only): the saved baseline lineup is null. Confidence can still be scored.
  3. **Missing rules**, then **not a points league**.
  4. **Missing player:** any player in that comparison's differing player-days. A merged player who is only in shared player-days, or in neither lineup, doesn't matter.
  5. **Missing box score:** any differing player-day has no row on its saved date. A postponed game counts as missing, and its points on a new date don't count.

### Matchup odds
- **Lift** is `0.25 − (p − y)²`. `p` is the saved confidence (the chance to win), and `y` is 1 for a win and 0 for a loss. A coin flip's Brier score is 0.25. **Confidence event:** a win. Lift and confidence always have the same status and reason.
- **Which matchup:** the league's matchup whose `period` is the saved week (`detail.week`) and where one side is the user's team (`my_team_external_id`). The forecast looked it up the same way. The result is ESPN's official winner.
- **Once the window closes, these run in order:**
  1. **Not ESPN:** can't be graded. Sleeper doesn't name a winner. Choosing one from its totals would mean scoring from platform points, which rule 9 doesn't allow.
  2. **No matchup found**, more than one found, or it has only one team: can't be graded. The order of the rows never chooses the matchup.
  3. **No official winner yet:** waiting.
  4. **Wrong scoring periods:** can't be graded, with a warning, because the forecast may have used the wrong matchup too. Each side of the matchup must list at least one scoring period (`points_by_period`), and every period on both sides must fall in the saved week. Period 1 is opening night (`nba.season_start`), and each later period is one day after the one before. The week's dates come from `matchup_week_bounds`. If there's no opening night to count from, this check fails.
  5. **Tie:** can't be graded, with the reason "tie", because the forecast doesn't predict ties. The count for this reason is the number of ties.
  6. Otherwise, it's scored.

### The summary
A **league-week** is a league and its saved week (`detail.week`). Call types are never combined.
- **Counts:** each call type shows its headline calls and repeats. For lift and confidence separately, it shows how many are scored, waiting or can't be graded (by reason), and how many league-weeks the scored ones cover.
- **Average lift:** odds show one average, over every call with scored lift. Lock or pass and streaming show three numbers:
  - **How often the choices differ:** out of every headline call whose window has closed and whose two choices are both known. Nothing else leaves a call out, and both counts are shown.
  - **Average lift when the choices differ**, over calls with scored lift. This is the one that shows which choice is better.
  - **Average lift over every call with scored lift.** Matching choices count whenever the key and week can be read, but differing ones can be left out for other reasons too, which pulls this average toward 0. The number of differing calls whose lift can't be graded, for any reason, is shown next to it.
- **Inconclusive:** when the second result is shown, each of its two average lifts is compared with the main result's, before rounding. If one is positive, zero or negative and the other isn't the same, that average is marked inconclusive. If the main result has no calls in an average, there's nothing to compare. Brier scores are shown side by side and never marked.
- **Intervals:** each average lift in the main result gets a 95% interval from resampling whole league-weeks, because calls in the same week are related. It needs at least five league-weeks with calls in that average, and is only a rough guide.
  - Sort those league-weeks by league ID (as text), then week. Start a new `random.Random(0)` for each interval and make 10,000 resamples. Each one is `rng.choices(league_weeks, k=len(league_weeks))`.
  - A resample's average is its total lift divided by its number of calls, so a league-week drawn twice counts twice. Sort the 10,000 averages. The interval runs from the 250th to the 9,750th, counting from 1.
- **Confidence:** the Brier score is the average of `(confidence − y)²` over the scored confidence results. Once a call type has 20 of them in the main result, it also shows five calibration buckets: 0–0.2, 0.2–0.4, 0.4–0.6, 0.6–0.8 and 0.8–1. A value on an edge goes in the upper bucket, and 1.0 goes in the last one. Each bucket shows its count, average confidence and average `y`, and an empty one shows only its count.
- **Incomplete** until enough headline calls have scored lift in the main result. Lock or pass and streaming need 20 whose choices differ, from at least five league-weeks. Odds need 20, and each is already its own league-week. That's stricter than the report card's `MIN_GRADED_CALLS`, because matching choices can't show which one is better, and 20 calls from one week aren't 20 independent results. The numbers still show, marked Incomplete. A result can be both Incomplete and inconclusive. An average with no calls shows as "none", not 0. There are no letter grades.

## Why
- **M4 adds AI on top of these calls.** If a call type rarely differs from the simple choice, or differs without beating it, that's worth knowing before AI explains those calls.
- **A streaming call can't be scored fairly without its lineups.** Building them later from real results would use information the call didn't have. Saved calls can't be edited, so every week without this change adds calls that can't be graded.
- **Scoring a player's points alone would be wrong.** An added player helps only when he starts, and the player dropped might have started too. Only whole lineups count both.
- **Whole league-weeks, not single calls:** calls in the same week share players, games and a schedule. Treating them as independent would make the interval too narrow.
- **Each result lists what it needs:** a problem with data a result doesn't use can't change it. Dropping the whole call anyway would lose results we know, and which calls were lost would depend on unrelated gaps.
- **One reason for each result:** a fixed order keeps the counts adding up and makes them repeatable.
- **One headline call for each add:** the weekly run repeats every day, so the same add can be saved again with a different drop. Counting each one would count nearly the same decision more than once.

## Rejected
- **A grades table now.** `restore_backup` refuses a backup whose tables don't match `BACKED_UP` (ADR 0031). A new backed-up table would stop the updated code from restoring the backups we already have. That needs solving first, and so does avoiding a clash with M4's migration.
- **Treating every missing row as 0.** A gap in our data would look like a player sitting out.
- **Only leaving out calls with missing rows.** If they're mostly sat-out games, the result would look better or worse than it should, with no sign of it.
- **Judging a PASS by the best later game.** Nobody knows in advance which game that will be, so PASS would look better than it could ever be.
- **Using real lineups to score a streaming call.** They include the user's own choices, so the score would measure those too.
- **Rebuilding the lineups for older streaming calls.** The exact inputs weren't all saved with the call, so the result would be a guess.
- **Reasons that rule out a whole call.** Matching choices have 0 lift whatever happened, so a missing row, rules version or player can't change it. The share that differ and the count left out show the effect of scoring them anyway.
- **Counting a missing current game as 0 in a lock-or-pass call.** The call exists because he played and scored, so a missing row there can only be a gap in our data.
- **One score for every call type.** Points and probability scores use different units.

## Consequences
- **Results can change between runs** when box scores are corrected. They aren't official grades.
- **Lock or pass** uses the forecasts from when the call was made, without later updates. After the user taps "I locked this", that player gets no more calls that week (ADR 0034), so the taps affect which calls exist. Each score is for one decision, not the season.
- **Streaming** assumes the user made the earlier moves and that lineups stayed as projected. Moves can overlap, so their lifts can't be added up as points gained.
- **It's a small sample from one user's leagues.** It can't show that the app works for anyone else.
- **If players are merged,** saved calls keep the old ID, so any result that needs box scores for it can't be graded. If the merge falls between two saved streaming calls for the same add, the old and new IDs count as separate headline calls, because a match is never guessed.
- **If the user's saved team ID changes later,** odds could be scored for the wrong team, because the call doesn't save the team ID.
- **Not built:** grading for category leagues (that comes later), saved grades, letter grades, follow detection, miss causes, AI comparisons, take grading, a scheduled job and phone screens.
