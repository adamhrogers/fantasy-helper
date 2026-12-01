# ADR 0043: The AI chooses moves but can't change locks; confidence uses set levels

**Status:** Accepted · 2026-11-30 · builds on ADR 0004 (code computes), 0005 (registry before tip-off) and 0042 (saved daily sheets)

## Decision

The AI writer picks which of the engine's moves to recommend and explains them. It never invents a move, and it can't hide, reverse or argue with a lock-or-pass call.

- **Moves come only from the sheet.** Every draft item names a candidate ID from the briefing (`brain/briefing.py`). On a daily sheet the draft lists the moves it keeps, in order, and each gain is computed by code from the sheet's stored totals for that exact set and order (ADR 0042), so a move's gain depends on what is kept before it. On a weekly sheet the draft may keep only the first few engine moves (`WEEKLY_KEEP_LIMIT`), in the engine's order. An unknown candidate or a move the sheet doesn't allow is rejected (`unknown_candidate`, `move`).
- **Locks always stand.** Code adds every lock-or-pass call to the checked draft (`CheckedDraft.lock_calls`), whether or not the draft mentions it. A draft refers to a call only through its placeholder. Any sentence that uses a call's own words ("lock", "pass", "skip", "bench" and the like) is rejected as `lock`. So is a negation or a word of dissent ("not", "wrong", "mistake", "ignore" and the like), before or after the call, in any sentence that names a call or talks about the engine's calls. A lock's item takes no challenge. This is strict on purpose: a summary that says "skip them all" or "ignore the engine's calls" hides the calls as surely as an item does.
- **Confidence uses set levels.** Each item's confidence is `low`, `medium` or `high` (`domain/drafts.Confidence`). The writer shows only the word. It's never turned into a number or a probability.
- **Nothing is graded from the writer yet.** The engine's calls stay the ones logged in the registry. Saving AI drafts and their calls comes in A6.

## Why

- The engine computes every move and every number (ADR 0004). Letting the AI choose among scored moves gives it room to judge what matters this week without giving it room to make up a move.
- Lock-or-pass calls are logged before tip-off and never edited (ADR 0005). A report that quietly contradicted a logged call would make its grade meaningless, so the call is added by code and the draft can only explain it.
- Set levels can be compared across drafts and graded later. A free-form number would look like a computed stat when it isn't one.

## Rejected

- **Let the AI propose its own moves.** Code would have to score them after the fact, and an unscored move could reach the report.
- **Let the AI drop a lock it disagrees with.** The challenge field exists for disagreement with a move. A lock call stands as made.
- **A numeric confidence (0–100).** It reads as a computed probability, and the guardrails reject typed numbers anyway (ADR 0044).

## Consequences

- A draft that never mentions the locks is still accepted: the calls are added anyway.
- The `lock` check can reject harmless wording. Rejections are counted by reason, and the word list is loosened only if the counts show it's needed.
- When the draft fails, the engine-only report is used, so the moves and locks are always there.
