# ADR 0072: A check every 15 minutes saves Sleeper's lineups at tip-off

**Status:** Accepted · 2026-12-31 · builds on ADRs 0014, 0025 and 0028, changes ADR 0033 · ADR 0074 added the live numbers, which write to the database and need the ESPN login

## Decision
- **What:** a new job, `watch` (`fh watch`), runs every 15 minutes from 10:01 to 22:46 Eastern. While a game is still to start, or started less than half an hour ago, it saves each Sleeper league's rosters to the raw store. It writes nothing to the database, calls no model and costs nothing (below).
- **The next morning's ingest puts each finished day together from those saves.** Each player is where he was in the first save after his own game's listed start, up to 30 minutes after it. With none there, the last save before the start stands in, and the run warns about last night's. A player with no game that day is where the last save used has him. The slots are the ones the league had that day. A day whose saves can't cover its games, or can't be read, keeps the roster it had, with the same warning.
- **It starts the evening snapshot.** Google gives three free schedules and all three were used, so the check took the evening snapshot's. Every check from 17:16 to 18:46 starts it while any file of the evening set is still missing, so one failed check, or a run cut short, can't cost a snapshot. During an outage at ESPN or Sleeper that means a new run, and its alerts, every 15 minutes until 18:46.
- **It asks Sleeper for a fresh answer.** Sleeper's servers can hand out a copy up to ten minutes old (its headers say so: five minutes, then five more while a new one is made). A number in the address that changes each time gets the lineup as it is.
- **It's quiet.** The check never messages the phone, because it runs 52 times a day. It pings Healthchecks only when it finishes cleanly, and Healthchecks alerts after about 45 minutes without a ping.
- **It gets no league login.** Sleeper's rosters are public. The job reads the database only to know which leagues and games there are, so it's given the database address and not the encryption key. It does run as the report jobs' account, which may read that key in Secret Manager. An account of its own was considered and left out, because the next step (updating the ESPN leagues during the day) needs the ESPN logins anyway.

## Why
Adam asked whether the morning report knows who was really started or benched (2026-12-31). For ESPN it does: ESPN shows any past day's lineup, and ingest reads it. Sleeper only shows the lineup as it is now, and the app read it once, at about 06:17 on the day of the game. In 38 game days, on 19 of them at least one of Adam's players who played had moved between the bench and a starting slot by the next morning (39 of 209 player games; some of those moves may have come after the game).

In a lock-in league that matters twice: a game on the bench never counts, and a starter can be benched again after his game.

15 minutes is how often the NBA publishes its injury report. Reading that report, and updating the app's numbers when something changes, is the next step and will use the same check.

## Cost
Cloud Run bills at least a minute for each start. 52 a day is about 97,000 of the 240,000 free CPU seconds a month. The saves are a few kilobytes each.

## Rejected
- **A schedule of its own beside the evening snapshot's.** A fourth schedule is the first one that costs money.
- **Checking only at each game's start.** Start times differ every day, so something would have to make a schedule daily, and one missed start would lose that game.
- **Saving to the database.** Fifty rosters a day per league, to use two or three of them.
- **The newest save of the night.** It would show a starter who was benched after his game as never having started.
- **An alert for each failed check.** The next one makes up for it.

## Consequences
- The day's Sleeper roster in `roster_entries` is replaced the next morning, as ESPN's already was. `facts/daily._at_tip` still applies the day's moves, for a day with no save near the start; on the others that changes nothing.
- A move between a game's listed start and the save up to 15 minutes later counts as made before it. Sleeper locks a player at his start, so this should be rare. It wasn't tested.
- Days before the check began can't be recovered.
