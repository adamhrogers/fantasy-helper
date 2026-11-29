# ADR 0037: Lock-in v2: the opponent's locks, told by the user, and the chance to win

**Status:** Accepted · 2026-11-29 (stage 1 of 3) · builds on ADR 0005 (append-only evidence), 0020 (hot reads), 0022 (one box score for every league), 0033 (the daily report) and 0034 (locks come from the user)

Lock-in v2 comes in three stages, one PR each (roadmap, "Direction: lock-in v2"): (1) the opponent's locks and a real mid-week chance to win, (2) a head-to-head view of both teams' best players, (3) lock calls that maximize the chance to win the matchup. This ADR records stage 1; the later stages add an Update below.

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
- **Two assumptions about the platform** are checked by the end-of-week card rather than relied on blindly: a player who never locks counts his last game played, and a locked player can't be moved to the bench later in the week.
- **The final check needs games on the week's last night** (the matchup is only worked out on a night with games) and a stored lineup for every day of the week. A week that misses either has no check.
- **Known limits, where the forecast and the final check read different inputs:**
  - the forecast and the card read the latest roster and its current slots, so a game played on a day he sat on the bench can still be tapped and counted in the forecast, while the final check counts started days only (from each day's stored lineup);
  - a starter dropped mid-week is missing from the forecast and the card (both read the latest roster), while the final check still counts him from the stored lineups.
  Either can make the mid-week chance a little off; neither changes the final check. Stage 2 can read per-day lineups for the forecast too.
- **Opponent taps are user-made data** in `game_locks`, backed up with it (ADR 0031).
- **Reports saved before this change** have no opponent card; the next morning's do.
- **Not built yet:** the head-to-head view (stage 2) and calls that weigh the matchup (stage 3, logged as `engine-v2`, falling back to points-only when the opponent's info is missing).
