# ADR 0037: Lock-in v2: the opponent's locks, told by the user, and the chance to win

**Status:** Accepted · 2026-11-29 (stages 1 and 2 of 3) · builds on ADR 0005 (append-only evidence), 0020 (hot reads), 0022 (one box score for every league), 0033 (the daily report) and 0034 (locks come from the user)

**Update, 2026-12-31 (ADR 0069):** Sleeper's own score is no longer shown during a lock-in week, and the final it is checked against comes from the standings.

**Update, 2026-12-25 (ADR 0056):** the head-to-head card of stage 2 is gone from both reports. Its facts stay on the weekly sheet for Claude's tools.

Lock-in v2 comes in three stages (roadmap, "Direction: lock-in v2"). Stages 1 and 2 are one PR each, and stage 3 is split into steps 3A, 3B and 3C (the plan is at the end). They are: (1) the opponent's locks and a real mid-week chance to win, (2) a head-to-head view of both teams' best players, (3) lock calls that maximize the chance to win the matchup. The Decision below is stage 1; each later stage adds an Update at the end.

## Decision
- **The opponent's locks are taps, in the same table and through the same routes as the user's own** (`game_locks`, `PUT`/`DELETE`/`GET /v1/locks`, ADR 0034). A lock is keyed on the player and the game, not on whose team he is on, so no migration or new route is needed.
- **A card for them at the end of a lock-in league's daily report** (`CardKind.OPPONENT_LOCKS`). It lists the opponent's starters (his stored lineup's starting slots) who have played a game this week before today, with **one tap per game played** ("he locked this one"). Once a game is tapped the others go away, with an undo, so a starter never shows two locks. **There is no "didn't lock" button:** for the opponent, not tapping means *not known*, never "not locked" (for the user's own players it means still deciding, ADR 0034). The card carries the ids the app sends back (`data.players[].player_id`, `games[].game_id`); `CardView` stays generic.
- **One rule picks the game that counts:** the first tap, in tap order, among the games he played (`domain.locks.first_locked_game`, the same rule as the user's own locks). A game played on the bench never counts.
- **How a starter is valued in the forecast:**
  - tapped: that game's score, from our own box scores in the league's scoring (rule 9), with no spread;
  - games still to play: the engine's optimal-locking value (`engine.lock_in.week_value`), mean and spread;
  - done for the week and not tapped: his last game (the platform's default when a player never locks), and **for the opponent the spread of the games he played is kept**, because he may have locked an earlier one without anyone saying so. For the user's own team untapped means not locked, so there's no spread.
  This is `pipeline.weekly.lock_in_value`; the "untold" count is the opponent's starters with a game played and no tap.
- **One forecast for both reports.** `pipeline.weekly.matchup_forecast` gives both teams' projected week and the chance to win; the weekly overview and the daily card read the same function. A lock-in projection covers the whole week (each starter's one game), so nothing is banked on top. The title gives the chance and the untold count ("62% to win (4 of 10 starters untold)"); with nothing untold the count is left out.
- **A tap counts from the next report.** Reports are written once by the morning run and read as stored (ADR 0020), so the card says a tap made now counts from tomorrow's. The API doesn't re-run the engine on a tap.
- **The end-of-week check.** On the matchup's last night (`final`) the daily run counts each team's week itself: every player counts one game played on a day he was in a starting slot (from each day's stored lineup), the first tapped one, else his last. That total is compared with the platform's final (`reported_matchup_points`), as a check only (rule 9). **A match says nothing; a difference gets its own card** ("Week N's final differs from Sleeper's"), which names the likely cause: a lock that wasn't tapped, or was tapped on the wrong game. With any day's lineup missing there's nothing sound to count from, so there is no check rather than a false alarm.

## Why
Adam asked for the opponent's week total and a real mid-week chance (2026-11-23). Sleeper doesn't show anyone's locks (ADR 0034), so the only source is the user, who often learns the opponent's locks from the app's own matchup screen. Treating the unseen part as uncertainty rather than guessing is the roadmap's rule for lock-in ("the engine should treat the unseen part as uncertainty and not guess"). Keeping the spread of an untold, finished opponent widens the forecast honestly, and the untold count tells the user how much a few taps would sharpen it. Reusing `game_locks` and one lock rule (`first_locked_game`) means the daily card, the weekly overview and the end-of-week check pick the counted game the same way from the same taps (the limits below are where their inputs still differ). The end-of-week check is the evidence that our counting rule matches the platform's: if it doesn't, a card says so the next morning.

## Rejected
- **A "didn't lock" button for the opponent.** The user rarely knows that for sure mid-week, and a wrong "didn't lock" would remove spread that should be there. Untapped stays unknown.
- **Counting an untold opponent at his last game with no spread.** It states a guess as a fact, and the chance would look surer than it is.
- **Reading or inferring the opponent's locks from Sleeper's weekly points.** The matchup response has no lock flags, and its mid-week numbers flip between pulls (ADR 0034).
- **A table or route for the opponent's locks.** `game_locks` is already keyed on the player and the game.
- **Re-running the forecast on every tap.** It would put the engine in the API's hot path (ADR 0020) for a number the next morning's report gives anyway.
- **Checking the final from the latest lineup only.** A player benched on Thursday may have started on Monday; only the per-day lineups say who started when.

## Consequences
- **One assumption about the platform** is checked by the end-of-week card rather than relied on blindly: a player who never locks counts his last game played. A second one, that a locked player can't be moved to the bench later in the week, was confirmed by Adam on 2026-11-29 ([lock-in rules](../reference/lock-in-rules.md)).
- **The final check needs games on the week's last night** (the matchup is only worked out on a night with games) and a stored lineup for every day of the week. A week that misses either has no check.
- **Known limits, where the forecast and the final check read different inputs:**
  - the forecast and the card read the latest roster and its current slots, so a game played on a day he sat on the bench can still be tapped and counted in the forecast, while the final check counts started days only (from each day's stored lineup);
  - a starter dropped mid-week is missing from the forecast and the card (both read the latest roster), while the final check still counts him from the stored lineups.
  Either can make the mid-week chance a little off; neither changes the final check. Both are fixed first in stage 3 (step 3A, below).
- **Opponent taps are user-made data** in `game_locks`, backed up with it (ADR 0031).
- **Reports saved before this change** have no opponent card; the next morning's do.
- **Not built in stage 1:** the head-to-head view (stage 2, the Update below) and calls that weigh the matchup (stage 3, logged as `engine-v2`, falling back to points-only when the opponent's info is missing).

## Update, 2026-11-29: stage 2, the head-to-head view

**What it is:** a read-only card (`CardKind.HEAD_TO_HEAD`) in lock-in leagues. It ranks both teams' starters and pairs them by rank, and shows each player's lock state this week.

- **Who and how:** each team's current starters (the same rule as the opponent-locks card), ranked by unrounded season average in the league's own scoring. Under 3 games this season, a player ranks last as "not enough games"; a projection never stands in for the average. Ties go by name, then player ID. Extra starters on one side have no counterpart. The ranking and pairing are pure (`engine.head_to_head`).
- **What each player shows:** a locked player shows the score that counts and its day, with no estimate. Anyone else shows his games before today, his games from today on (with any he is ruled out of, or that have no projection, marked) and an estimate with its spread. The estimate comes from `lock_in_value`, the function the forecast uses, with the same settings for each team. A player with no game before today and no projected game from today on shows no estimate.
- **Untapped means different things on each team.** The user's player is "not locked". The opponent's is "not tapped", which means not known. Validators on the facts reject either status on the wrong team.
- **"Before today" and "from today on", not "played" and "left".** The loader reads scores through the day before the report and counts today's game as still to come even if it has started, so "hasn't played yet" would be false in an evening run. The card's text says this.
- **No advice, no edge verdict and no column totals.** Advice has to be a logged call (ADR 0005), which is stage 3. The forecast picks each team's best lineup, so the rows may not add up to its totals, and the card says so.
- **Where:** in the daily report, after the lock cards and the recap and before the opponent-locks card; in the weekly overview, after the matchup card (and its mismatch card). The weekly FactSheet carries the same facts in an optional field, so older stored sheets still load. New sheets get different hashes. There is no card without an opponent, or if either team has no starters. It doesn't need anyone to have played.
- **No new query, table or route.** One builder, `pipeline.weekly.head_to_head`, serves both reports from what `load_weekly` already reads, which now also keeps each game's day. A tap shows in the next report, as in stage 1.
- **A failure stays small.** The daily run loads the week once, in a savepoint. If the card or its facts fail, only the card is dropped. If the forecast fails, only the chance is dropped. If the load fails, both are dropped. The lock calls and the opponent-locks card stay in every case. The weekly overview isolates the facts but not the card, which only formats facts that have already been validated.
- **On the phone:** a table with the columns "You" and the opponent's name. Its text is written in Python (`reports.head_to_head`) and shared with the bullets, so the phone computes nothing. The saved page shows the bullets, as does the phone if it can't read the rows. An app version that doesn't know this card kind shows them too. `CardView` stays generic: a flag lets a card's own component replace its bullets.

**Rejected:**
- **A projection when there are too few games:** it would rank two different kinds of number together.
- **Column totals or an edge per pair:** totals could disagree with the forecast, and an edge reads as advice no one logged.
- **Only bullets on the phone:** they don't put the two players side by side, which is the point.

**Known limit:** the bullets use two lines per pair and a card holds 30, so past 15 pairs they stop while the phone's table doesn't. The recorded lock-in league has 10 starters a side.

## The plan for stage 3 (approved by Adam, 2026-11-29; tabled the same day; nothing merged)

**Tabled (Adam, 2026-11-29):** it isn't needed for M3, and M4 comes first. The plan stays as approved, for whenever Adam picks it up. A first try at 3B's engine code failed its review and was never committed, so nothing should be built on it.

**Why it's split:** a lock also uses up a slot, so the best call for one player can be wrong for the team. Lock calls and start/sit calls affect each other, so both have to come from one simulation of the whole roster. The rules it must follow are in [reference/lock-in-rules.md](../reference/lock-in-rules.md).

The steps are built in order, with a detailed plan for 3A and for 3C that Adam approves before any building:

- **3A, slots and forecast fixes.** Save an optional slot with each lock (migration 0010). On the phone, locking a player asks which open slot he is in, from the ones he is eligible for. The slot from the last saved lineup is highlighted, there is no question when only one slot fits, and the answer can be corrected. The opponent gets no picker: his slots come from the saved lineup. Older locks use the saved lineup too, or count as unknown if there isn't one. A later lineup that disagrees gets its own card. The forecast keeps locked players in their slots and uses Sleeper's positions in Sleeper leagues. Both forecast limits under Consequences are fixed (a bench-day game can be counted, and a starter dropped mid-week goes missing).
- **3B, whole-roster lock-or-pass calls** (logged as `engine-v2`). For each option, simulate the rest of the week for both teams and pick the best chance to win, or the most expected points if the opponent's information is missing. It follows eligibility and tip-off order, closes used slots, counts bench players' later games and says which slot to lock. Simulated decisions never use later results. On small rosters, tests compare its calls with an exact check of every option. The pairs from stage 2 can help explain a call, but no call is based on one pair alone.
- **3C, start/sit calls and evening updates.** A card appears only when there is a real choice that day, with who to start, the slot, the deadline and why, from 3B's simulation. Each call is logged before the first affected tip-off (ADR 0005), and how it is graded is decided before the first one is logged. Grading needs a lineup saved closer to tip-off. After the 17:17 Eastern data, the app refreshes lineups and injuries, logs any changed call as a new one, leaves started games alone and notifies only when a call changes. It still misses later scratches and is too late for afternoon games. **Turning on the cloud job needs its own OK from Adam.**

**Out of scope (Adam, 2026-11-29):** adjusting projections for the opposing defense or for injured teammates. Calls use the projections the app already has.

**Rejected:**
- **Separate engines for lock and start/sit calls:** their advice could conflict in the same report.
- **Keeping the rules only in an agent skill:** calls come from code (rule 1), so code and tests have to enforce the rules. A skill can link to the rules file.
