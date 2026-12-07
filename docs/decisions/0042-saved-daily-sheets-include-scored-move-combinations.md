# ADR 0042: Saved daily sheets include scored move combinations

**Status:** Accepted · 2026-11-30 · builds on ADR 0004 (code computes), 0005 (append-only evidence), 0020 (read models) and 0041 (how saved calls are scored)

## Decision

Every daily run saves one **daily sheet** for each league whose data is ready: a `DailyFactSheet` (`domain/facts.py`), saved as `SheetKind.DAILY` in `fact_sheets`. It holds the facts the AI writer will read (the recap, the lock choices and the day's streaming moves) and the numbers needed to check any moves the writer picks. A5 makes no model calls, logs no streaming calls and changes no report card.

- **A separate class.** `DailyFactSheet` is its own model, not new fields on the weekly `FactSheet`. The weekly sheet's hash is pinned by a test, so weekly results can't change by accident.
- **Totals, not gains.** The engine scores up to six single moves (`engine/stream_sets.py`), each against no moves. It then stores the week's expected started points for **every** non-empty set of them that the adds left allow, as long as no two moves share an add or a drop. That's at most 63 sets. The gain of any choice, in any order, is the difference between two stored totals. Totals are stored unrounded, and only the writer's view rounds them. Every total comes from one helper that sorts the roster by player ID, so the same players always give exactly the same number.
- **Moves are chosen for variety.** The engine's own plan goes first, if each move works on its own. Next come ranked moves that share no player with those already chosen, then ranked moves with an unused add, then any left. The plan can drop a player it added earlier, so some of its moves don't work on their own. The plan is saved unchanged as `engine_plan`.
- **Why a league has no moves.** `move_status` records the first reason that applies: lock-in, categories, no add limit (no limit means no moves, as in the weekly plan), no adds left, none found, or scored.
- **Rows and IDs.** The date is part of the hash. An unchanged rerun reuses its row. Changed facts add a new row, because saved sheets are never edited. The run returns the **stored** row's ID, and later steps (A6) must use that ID, not "the latest". If the facts go A, then B, then A again, the newest row is B.
- **Lock choices come from the logged call**, not a fresh calculation. On a rerun the two can differ, and the logged call is the one shown and graded.
- **Errors and missing data are kept apart.** If the lock calls, the recap or this week's facts fail, no sheet is saved, so a gap can't look like "nothing happened". If the recap's data isn't loaded yet, the sheet is saved with no recap. If this week's facts aren't loaded yet, no sheet is saved, and that isn't a failure. A sheet failure is a warning in the run summary, with counts and kinds only. It never costs the report, its calls or its cards.
- **Inputs are sorted by player ID for daily, and weekly keeps its order.** Database row order isn't guaranteed and could break ties differently, which would change the hash. The streaming setup is now shared (`pipeline/stream_setup.py`), and a test shows it matches the old weekly code.
- **What the writer sees.** `writer_view()` leaves out IDs, hashes, versions, snapshot IDs, `no_move_points` and the set table. That view is tested against the existing 12K-token budget. A full-size sheet (six moves, 63 sets, full recap lists and long names) comes to about 8.2K tokens.

## Why

The weekly plan gives each move's gain assuming the earlier moves were made. If the writer skips or reorders moves, those gains are wrong. Saved totals for every allowed set let code check the writer's choice exactly, with no new engine call and no model arithmetic (ADR 0004). Saving the sheet gives each draft a fixed, replayable input.

## Rejected

- **New fields on `FactSheet`:** it would mix daily and weekly facts and put the pinned weekly hash at risk.
- **The top six moves by gain:** they could all share one drop, so none of them could be combined.
- **Sending the set table to Claude:** the writer doesn't need it, and it would double the prompt. Code uses it to check the draft.
- **Storing gains instead of totals:** a gain depends on which moves came before it, so one stored gain can't cover every order.
- **Sorting weekly's inputs too:** it could change weekly results in exact ties. Weekly results stay as they are.
- **One row per league and date, updated in place:** saved evidence is never edited (ADR 0005).

## Consequences

- In an exact tie, the daily and weekly plans may name different drops. **B1 must settle this before it logs any moves.** Settled by ADR 0048 (2026-12-07): both now plan from the week sorted by player ID.
- Real sizes, and whether six moves is usually enough, are still to be checked from the `daily_sheet_saved` log lines after the first scheduled runs. The saved bytes are compared with ADR 0021's estimate then.
