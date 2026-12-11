# ADR 0050: `evaluate_move` runs the engine on a live week

**Status:** Accepted · 2026-12-07 · builds on ADR 0049 (the read-only tool server), ADR 0042 (scored moves), architecture §7.1 (engine proposes, brain disposes); M4 A8

## Decision

`evaluate_move` is the tool server's sixth tool. It scores add/drop moves that a model or the user names, so a move the engine didn't propose still gets numbers from code (rule 1).

- **Inputs:** one to three moves, each a free agent to add, one of my players to drop and an optional `day` (the first day the move counts; today if left out), and the `league_id` as in the other tools.
- **The week comes from `facts.weekly.load_weekly`**, the same loader the daily and weekly runs use, sorted by player id (`pipeline.stream_setup.by_player_id`) as the daily sheet is. It is loaded in one read-only transaction and kept by the server for 15 minutes per league (`WEEK_TTL_SECONDS`), so later calls in a conversation read nothing.
- **Scoring is `engine.move_check`**, a pure module built on `project_week` with the same roster order as `engine.stream_sets`. A move the engine also scored gets exactly the engine's gain, to the last bit. Moves on a later day split the week: the dropped player keeps his games before that day, and the added player counts from that day on.
- **Answer:** expected started points with no move, and for each move on its own its points, gain and started games added; all the moves together when there are several; the engine's own move id (`m1` to `m6`) when it is one of the engine's scored moves made today; adds allowed and left; the engine's minimum gain; and warnings (the drop is a player the engine never drops, the drop is on IR, more moves than adds left). It uses the same 8,000-character cap as the other tools.
- **Refusals, each with a reason:** a league outside the scope; lock-in leagues and categories leagues (the engine plans no moves there); an add who is on my team, or isn't a free agent with a game left this week that can still be added; a drop who isn't on my team; a day outside today to the week's last day; a player added or dropped twice; more than three moves.
- It never makes, logs or saves a move. The registry is untouched.

## Why

- **Any free agent, fresh data.** A model asking "what about this guy?" usually means someone outside the top 40 the engine shortlists. A live load scores anyone with a projected game left, from the data as it is now.
- **One loader, one engine.** Using `load_weekly` and `project_week` means the tool can't drift from the engine: the integration test checks every one of the engine's scored moves against the tool's answer.
- **The cost is paid once.** The load is many reads (schedule, rosters, projections, the season's box scores), but a conversation pays it once per league per 15 minutes. The other five tools keep their one-SELECT rule (ADR 0049).

## Rejected

- **A precomputed read model written by the daily run** (every player's games and distributions for the week). One query per call, but it needs a migration and a table to keep in step with `load_weekly`. Unless it stored every free agent, it would cover only the shortlist. It would also be as stale as the last run.
- **Reading the saved daily sheet.** It holds per-day numbers only for players named in the engine's moves, rounded to two places, so it can't score a new player and couldn't match the engine exactly.
- **Rebuilding the week on every call.** Simple, but a chat that checks three ideas would pay the load three times.
- **Scoring moves in lock-in or categories leagues.** The engine has no streaming model there (lock-in moves are about locks, categories valuation is P9). Answering would mean inventing one.

## Consequences

- `evaluate_move` makes more than one SELECT, all inside one read-only transaction. `fh brain tools evaluate_move '{...}'` prints the count. Its real load time on prod data hasn't been measured.
- A week kept by the server can be up to 15 minutes old. Each answer carries its `as_of`.
- The engine's move ids in an answer come from the live week, so they can differ from the saved daily sheet's if data changed since the morning run.
- A move whose gain is below the engine's minimum (1.0) is still scored. `engine_min_gain` is in the answer so the writer can say so.
