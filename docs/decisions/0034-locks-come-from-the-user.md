# ADR 0034: Locks come from the user: a tap is data, not a call

**Status:** Accepted · 2026-11-23 · builds on ADR 0005 (append-only evidence), 0022 (one box score for every league), 0029 (the API) and 0033 (the daily report)

## Decision
- **One button, "I locked this", on a lock-or-pass card. There is no pass button.** In a lock-in league each starter counts one game a week. Sleeper doesn't show which game was locked, so the app learns it from the user. Not tapping is the pass: it means still deciding, and the card keeps asking until his next game tips off (Adam, 2026-11-23).
- **A lock is a row in its own table, `game_locks`** (migration 0009; row-level security on): the user, the league, the player, the game, when it was tapped, and the lock-or-pass call it answers. One row per league, player and game; tapping twice is the same lock and keeps the first time; undo deletes the row. It is data the user makes, **never the registry**: calls are logged before tip-off and never edited (ADR 0005), and a tap can be undone.
- **The tap and the call are joined by the call's own key,** found by the server (`lock_or_pass:<player>:<game>`, `domain.recommendations.lock_or_pass_key`), never sent by the app. A later grade can then tell a followed call from an ignored one: a lock call was followed if a lock was tapped before its deadline, a pass call if none was.
- **What a lock means.** It settles that player's week: the daily run gives him no card for the rest of the Sleeper week and logs no call for him (so the evidence holds only decisions that were open), and the recap card lists him as locked at his score. The weekly overview counts him at that game's score, counted from our own box scores in the league's scoring (rule 9, never the platform's number), with no spread. A lock is matched to a game of the player's own this week, so a lock never leaks into another week; with two taps in one week, the first tapped wins. Only a game he played that finished before today counts (the box score is in), and the daily and weekly reports share one rule for it (`domain.locks.first_locked_game`).
- **Three routes, all for the signed-in user** (ADR 0029's pattern): `PUT /v1/locks` (league, player, game), `DELETE /v1/locks` (the same body; nothing to undo is not an error), `GET /v1/locks` (the user's locks from the last 14 days, which is how a card shows it was answered after a reload). A league that isn't the caller's looks like no league (404); a league that isn't lock-in is a 422; a player that doesn't exist or a game from another season is a 404. `GET` is its own route, so the reports route stays one query (ADR 0020).
- **The card carries what the app sends back,** as `data.player_id` and `data.game_id`. The app builds the button from those only (a card without them, or of another kind, has no button), and `CardView` stays generic: it takes whatever the screen puts under a card.
- **Keyed on the player and the game, not on whose team he is on.** A lock by the opponent's player is the same fact. How the user tells the app about the opponent's locks, and how the calls use them, is the next piece (roadmap, "Direction: lock-in v2").

## Why
Locks can't be read from the platform: Sleeper's weekly numbers fit no rule against Adam's real locks (they flip between pulls minutes apart, session-handoff, 2026-11-06), so the only dependable source is the person who pressed the button. Until now a card could recommend a player he had already locked, and the mid-week numbers for a lock-in league had to ignore locks. One tap fixes both, and a tap that is not made costs nothing: a person who is still thinking does not have to answer anything. Keeping the tap out of the registry keeps the evidence clean: what we said, and when, never changes, and the tap is a separate fact beside it.

## Rejected
- **A pass button.** It adds a tap and gives nothing the code can use: the app can't tell "decided to pass" from "didn't look", and the card already asks again until the window closes.
- **Recording the tap in `recommendations`.** That table is append-only on purpose; a tap can be a mistake, and undoing it would be an edit.
- **A lock flag on the roster row.** Rosters are replaced on every ingest, so it would be erased the next morning.
- **Reading locks from Sleeper.** The matchup response has no lock flags (the M2 spike).
- **A `decision` column or a `week` column.** With only locks there is one meaning; the week is a function of the game's date, and storing it would only let the two disagree.
- **Sending the locks inside the reports answer.** It is a second query on the app's hot read for something that changes on a tap.

## Consequences
- **A player locked in Sleeper but never tapped still gets a card.** A missed decision costs points; a card for a locked player costs a glance. The recap card says how the app learns locks.
- **Reports saved before this change have no ids on their cards,** so their lock cards have no button; the next morning's do.
- **The table is user-made data, so it is backed up:** the nightly backup copies it (ADR 0031). `scripts/readonly-setup.sh` must be re-run for the read-only login to see it ([runbooks/read-only-access.md](../runbooks/read-only-access.md)).
- **Not built:** the opponent's locks, the head-to-head ranking and calls that weigh what the opponent has locked (roadmap, "Direction: lock-in v2").

## Update, 2026-12-25: a lock can be recorded late
The lock button only offers a player's most recent game, and only until his next one tips off. Someone who locked in Sleeper and forgot to tap had no way to say so once he had played again. **The league screen now has "Locked an earlier game?"**, closed by default: each of the user's unlocked starters, with a tap for each game he played this week that has no button above. It works like the opponent's locks (ADR 0037): same taps, same table, same routes, and the first tap is the one that counts. A tapped player moves to the Locked list, where the undo is.

- **It is a record, not advice.** The app can't check it against Sleeper, so it takes the user's word, and nothing about the logged calls changes. `locked_at` stays the time of the tap, so a late one is recorded after the call's deadline. A future grade of followed calls has to treat a late tap as "locked, time unknown", not as an ignored call.
- **The same limit as the opponent's taps:** a game played while on the bench can be tapped, though it never counts.
- **Rejected: listing all his games in Lock or wait.** Most days there is nothing to correct, and that list is for decisions.
