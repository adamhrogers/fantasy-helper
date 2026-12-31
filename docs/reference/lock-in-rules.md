# Lock-in rules

How lineups and locks work in a Sleeper lock-in league. This is the one place the rules are written down: code, tests, prompts and any future skill follow or link to this file and don't keep their own copy. Each league's slots and scoring come from its own settings (rule 9).

## Confirmed by Adam, 2026-11-29

1. **A game played on the bench never counts,** even if the player is moved into the lineup later.
2. **Benching a player after he plays gives up that game for good.** Starting him again before his next game doesn't bring it back.
3. **A replacement can play the same day.** After a starter plays, he can be benched for another player whose game hasn't started, and that player's game can count. If the replacement's game has already started, it can't. Decisions follow tip-off order, not just the day.
4. **Before he is locked, a player who has played can move to another open slot** he is eligible for, and that game can still be locked there. A lock call can therefore name the slot.
5. **A lock closes its slot for the week.** The locked player stays in that slot, and nobody can move in or out of it. A team can run out of slots a player is eligible for.

## How we model it

- **Lineup decisions are made before each game starts.** Sleeper lets a manager swap players during a game, but the app never plans on it (Adam, 2026-11-29).
- **A game can be locked only until the player's next game tips off** (how the code has worked since M2; not one of the rules above).

## Assumed, not confirmed

- **A player who is never locked counts his last game played.** The end-of-week card checks our count, which relies on this, against the platform's final (ADR 0037). What counts in a slot that several players used during the week, with none of them locked, isn't known either. **Sleeper's [help page](https://support.sleeper.com/en/articles/6522833-lock-in-mode-details) says otherwise** (read 2026-12-31): it takes his team's final game of the week, so he gets 0 if he sat that one out. The code still counts his last game played.

## Where the rules apply

Today's calls (`engine/lock_in.py`) look at one player at a time and don't use slots. Steps 3A to 3C would change that, but they're tabled since 2026-11-29 (ADR 0037, "The plan for stage 3").
