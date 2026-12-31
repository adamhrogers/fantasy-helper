# ADR 0075: You, Carter and the numbers on one scoreboard

**Status:** Accepted · 2026-12-31 · builds on ADRs 0004, 0005, 0013, 0041, 0061, 0067, 0069 and 0071

These rules were committed before any add or take was scored, so the results couldn't shape them. A change after the first results goes in a dated Update that says what had been seen by then. Adam approved the plan on 2026-12-31.

## Decision

**Adds are the shared question.** The user, Carter and the numbers all answer "who is worth adding", so adds are what is put side by side. Takes are scored on their own. Everything is worked out when asked for (`fh report grades`), saved nowhere, and uses no model.

### Whose adds
| Whose | What counts |
|---|---|
| The user | Every completed free agent or waiver add by the user's team, from the league's own transactions |
| Carter | The add of the day (ADR 0067), and the first call on an add in the chat (ADR 0071) |
| The numbers | The rest of season adds logged each morning (ADR 0061) |

- **The same add and drop in a league counts once,** from the first time. Standing pat counts once for each set of players it was asked about. Carter's add of the day names no drop and asks about 7 days, so the same player counts again only once 7 days have passed since the pick of him that last counted.
- **A changed mind in the chat** is scored and shown beside the first calls, never among them.
- **Calls logged during the day** (`agent_setup` "live") and moves Claude's report kept from the engine's are counted as left out. The first knew more than the morning did, and the second are the engine's own.
- **An add the app had suggested** (a morning call of any kind, or Carter, that Eastern day, logged before the user's move) counts for both and is marked. A streaming move is logged once a week however many mornings show it, so it holds until that week's Sunday.
- **The user's average is shown twice:** for the season, and since the numbers' first logged add in that league. The numbers weren't logged before, so only the second compares the same weeks.

### The two scores of an add
Both use our own box scores and the league's latest rules, the same for all three sides. Only points leagues are scored.

- **A game counts** if it tipped off after the move. A call's moment is `created_at`, a free agent's is the transaction's time. A waiver claim's stored time is when it was made, not when it went through, so it counts from the first saved daily roster with the player on the user's team, up to 7 days after the claim. If he was on the roster the day before the claim too (dropped and claimed back), the claim's own day is skipped.
- **First 7 days:** the move's Eastern day and the 6 after it. It is the points of the player added less those of the player dropped, added up, a game not played as 0. In a lock-in league it is points a game played instead, because one game a week counts there. It is final at 8 AM Eastern on the day after, once box scores for the last day are in, or 48 hours later without them.
- **Since then:** points a game played by the player added, less the same for the player dropped, over every game from the move until now. It needs 3 games by each, and it keeps moving until the season ends.
- **A dropped player is scored whoever has him next,** because the question is whether he was worth keeping.

### What each add is compared with
- **The user's** stand on their own: added less dropped.
- **The numbers'** also show the simple choice saved with the call (the best season average, for the same drop).
- **Carter's in the chat** also show what the numbers would have done with the same players. Standing pat is worth 0.
- **Carter's add of the day** names no drop, so it has only one score: its player less the numbers' pick from the same morning.

### Takes
- **The question:** his fantasy points a game over the games he plays after the take, against what the app expected the moment it was written. That is the number the take form shows (`facts/player_numbers.py`), worked out again from what was saved by then.
- **The scoring** is the user's ESPN points league's, because a take belongs to no league. With more than one, the first by name; with none, any points league.
- **Right** if he landed more than 1 point a game to the side the take named, **wrong** if more than 1 the other way, **about as expected** in between.
- **Too early** under 3 games for a 7 day take, or 5 for a longer one. If the take is over by then, it can't be scored.
- **When it's over:** a take for some days after exactly that many days, a season take after the season's last game, and either one when the user replaced it. Like an add's 7 days, it is final once that day's box scores are in. Until then the score is "so far".
- **A replaced take still counts,** up to the moment it was replaced, so a changed mind can't hide a miss.
- **Only games he plays count.** A take says how good he is, not how healthy.
- **A take with no direction isn't scored,** and is counted.
- **The luck check:** for each scored take, the share of all players for whom the same direction would have been right over the same days. Those are the players with 3 games before the take and enough after it. The board shows the average share next to the user's own.

### Averages
- Each average shows how many adds it comes from, and what was left out by reason. Under 20 it says "too early to tell".
- With five or more league-weeks (by the Monday of the move) it also shows ADR 0041's interval, a rough guide.
- **No combined winner.** The user's adds are the ones they chose to make, on days they chose. The app's come every morning.

### Sleeper matchup odds (changes ADR 0041)
The winner of a Sleeper matchup is the side with the higher final in the standings (`league_data.weekly_finals`, ADR 0069). That is what the league itself recorded, checked against its wins and losses when saved, not our score. ADR 0041 left these out because only the unreliable matchup points existed. With no final, the call waits until 7 days after its window closes, then can't be graded ("no saved final"). The first week with a final is week 11. Checks for scoring periods are ESPN's only. A tie is still a tie.

## Why
- Adam asked for all three to be tracked, moves included as they age (2026-12-27). One score at 7 days would miss the slow ones, and one for the season would say nothing for months.
- A shared drop makes an add comparable: adding a good player for a better one is a bad move.

## Rejected
- **Scoring takes and adds together.** They answer different questions in different units.
- **Grading a season take only in April.** It would teach nothing this season.
- **Letting a replaced take disappear,** or a take without a direction be read by a model.
- **Counting games a player missed against a take.**
- **Saving the grades.** ADR 0041's reasons hold.

## Consequences
- **Carter's side is empty** until the add of the day or the chat is turned on, and missed days can't be filled in: a pick only counts from before the games.
- **An add with no drop in the same move** (an open spot, or the drop made separately) can't be scored on its own, and neither can several adds in one move. Both are counted.
- **A player merged into another record since** can't be scored in a saved call, because the call keeps the old ID. It is counted.
- **Pairs share players,** so the adds in an average aren't independent.
- **A dropped player who hardly plays again** leaves the "since then" score too early for good. The first 7 days still has him at 0.
- **Not built:** the page in the app (next), categories leagues, drops, starts, trades and takes about a team.
