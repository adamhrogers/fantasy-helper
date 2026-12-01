# ADR 0046: AI and engine calls have separate rows, and how repeats count

**Status:** Accepted · 2026-11-30 · builds on ADRs 0005, 0041 and 0043

## Decision
- **Each move the AI keeps is its own registry row,** beside the engine's row for the same move, never in place of it. Its key is `ai:{setup}:{report date}:{engine key}` (`domain.recommendations.ai_key`), where the engine key is unchanged (`stream:{week}:{add}:{drop}` today). A setup name can't be empty, contain `:`, or be `engine`, the engine's own producer name.
- **The rows are logged through `log_call`** (`registry/ai_calls.py:log_ai_moves`), like the engine's, so they are logged before tip-off and never edited. Every number comes from code: the expected value is the step gain the saved daily sheet holds for the AI's order (ADR 0042), and the confidence is the fixed value code stores for the AI's word (0.55, 0.70 or 0.85, `domain.brain_attempts.CONFIDENCE_VALUES`, per decision 4 of the M4 plan). It is a starting value for grading, not a measured probability, so reports still show only the word (ADR 0043). The baseline is the engine's move at the same rank, or no move when the engine made fewer. `detail` records the AI's rank, the attempt ID and the engine row's ID when there is one. The row's `inputs.fact_sheet_id` and `producer.trace_id` tie it to the sheet and the trace.
- **A key that already has a row returns that row,** with its own values, never the new draft's. So a rerun, or the same move kept again by a reused draft, changes nothing.
- **At or after tip-off nothing new is logged,** whether the draft is new or reused (ADR 0047): a move whose row already exists comes back as it was saved, and any other is left out.
- **The grader scores one producer per pass** (`grade_calls(..., agent_setup=...)`). The engine's pass reads only keys without the `ai:` prefix; an AI setup's pass reads only `ai:` keys that name that setup. Within a pass the headline rules of ADR 0041 are unchanged and read the engine key inside the AI key, so the report date is ignored: an AI move counts once a week, by its first row, however many daily reports kept it. An AI result and the engine's are compared side by side and never added together. `fh report grades` still grades only the engine.

## Why
The point of M4 is to see whether the AI beats the engine on the same days. That needs both answers saved untouched, before tip-off, under keys that can't collide. Putting the date in the AI key keeps each report's choice on record, and reading the engine key inside it stops a move the AI keeps for days from counting more than once. One producer per pass means a move both made is never double-counted.

## Rejected
- **One row per move, with the AI as a flag on the engine's row.** The registry is never edited, and the AI's confidence and order differ from the engine's.
- **An AI key without the date.** A later report that drops and re-adds a move would have nowhere to record it.
- **Grading every producer in one pass.** An AI move and its engine twin would be counted twice.

## Consequences
B2 calls `log_ai_moves` from the daily run once the engine's calls are committed. Comparing setups is a query over `producer.agent_setup`.
