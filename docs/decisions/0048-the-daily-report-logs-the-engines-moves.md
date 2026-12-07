# ADR 0048: The daily report logs the engine's moves, and both runs break ties the same way

**Status:** Accepted · 2026-12-07 · builds on ADR 0005 (append-only evidence), 0041 (how saved calls are scored), 0042 (saved daily sheets) and 0046 (AI and engine calls have separate rows); settles the tie left open in ADR 0042

## Decision

M4 B1. The daily run now logs the engine's streaming plan and shows it in the daily report, with no model call, so the engine-only report that M4 B2 falls back to has the moves too.

- **Where.** In a daily-lineup points league with an add limit and adds left, `pipeline.daily` loads the week once (`load_weekly`) and uses it for both the moves and the daily sheet. Lock-in and categories leagues get no moves, as in the weekly overview.
- **The same call as the weekly run's.** Both runs build each call in `pipeline/stream_calls.py`: the same claim, baseline, confidence, outcome window and `detail` (`week` and the three `lineups` it is graded against), under the same key, `stream:{week}:{add}:{drop}`. The daily run starts first each morning, so it usually logs a move first. The weekly run then finds that row and shows it as logged, and the other way round. A rerun logs nothing new, and every card shows the row as logged (ADR 0005).
- **Ties are broken by player ID in both runs.** The weekly run now plans its moves, and builds their lineups, from a copy of the week with my players and the free agents sorted by player ID (`stream_setup.by_player_id`), as the daily sheet already did. Everything else in the weekly overview still reads the week as loaded. So in an exact tie both runs name the same drop, and the weekly run never logs a second, different move for the same morning.
- **Only while a game is left.** Calls are logged only while the week's next game is still ahead (`first_tip_utc`); after the week's last tip there are no moves and no card.
- **The cards.** One `move` card per move, in the plan's order, before the recap: title "Add X, drop Y", the expected gain and the extra games started, how often it comes out ahead, and the logged row's ID. The body says "Engine plan" (with "move 2 of 3" and "Counts on the moves above being made first" after the first, since each gain assumes the earlier moves were made), and the first card gives the adds left. The phone app draws them as it draws any card; nothing in `web/` changes. The weekly overview's move cards are the same card (`reports/moves.py`) with an empty body.
- **Failures.** Logging the moves runs in its own savepoint. If it fails, the run warns ("the engine's moves failed …", counts and kinds only), retries if a retry can help, and the recap, the report and the daily sheet still ship. A recap that fails beside logged moves is a warning, as it already was beside lock calls, and the report ships with the move cards.

## Why

The AI step (B2) chooses among the engine's moves and falls back to the engine-only report when anything goes wrong. That fallback must already hold the moves, logged before tip-off so they can be graded. Building the call in one place means the daily and weekly runs can't drift apart, and whichever logs first saves the lineups grading needs (ADR 0041): a first row without them could never be graded, and a later one can't replace it.

## Rejected

- **Leaving weekly's order alone and logging daily's moves only when they match:** two plans for the same morning would still both be shown, and a tie would silently drop the daily moves.
- **Sorting the whole weekly sheet:** it would change the order of other weekly facts (free agents, players in a tie) for no gain. Only the plan and its lineups need the same order.
- **Logging the scored moves (up to six) rather than the plan:** they're candidates for the AI to choose from, not recommendations. Logging them would grade moves the engine never recommended.
- **A "no moves today" card:** silence is the rule when there's nothing to act on, as in the weekly overview.

## Consequences

- Weekly results change only in an exact tie, where the drop named is now the lower player ID's.
- The daily report's move cards and the weekly overview's can differ on the same morning only if the facts changed between the two runs (newer projections); each shows the rows it logged or found.
- B2 can match each AI pick to the engine's row at the same rank by its key.
