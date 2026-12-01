# ADR 0047: The attempt log and draft reuse

**Status:** Accepted · 2026-11-30 · builds on ADRs 0038, 0039 and 0040

## Decision
- **One row per model attempt in `brain_attempts`** (migration 0010), saved in a short transaction of its own right after the attempt ends, so a later failure in the run can't lose it. It is never edited: a trigger refuses every update and delete. Row-level security is on, with no policies, like every table. Its typed columns hold the app run ID, the purpose (`report` or `preview`), the report kind and date, the sheet's ID and hash, the attempt number, the setup, model, effort and prompt version, the trace and request IDs, the gateway's outcome, the token counts, and the cost with whether it is a worst-case estimate (ADR 0040).
- **Only an accepted attempt keeps its draft,** as JSON. The database enforces it: a draft needs outcome `ok`, and a draft that is there must be a JSON object, so a missing draft is always SQL `NULL`, never JSON `null`, and a backup restores it exactly.
- **The app run ID is made when the run starts** (`fh run daily|weekly`), not when its `runs` row is written at the end, and it is not a foreign key: the `runs` row may not exist yet, or ever, for a run that crashes. A preview uses an ID of its own. The run is logged under the same ID whether it finished or failed, and its `model_cost_usd` is the sum of its attempts, read in the same transaction that writes the row: $0 for a run that never reached the AI step.
- **Spending is counted across reruns.** Before a call, what every saved attempt of the same purpose, report kind and report date has cost, across all runs, counts against the $1 limit (ADR 0040), so rerunning a report or a preview can't spend it again.
- **A matching accepted draft is reused for free.** When the league, report kind and date, sheet ID and hash, setup, model, effort and prompt version all match a saved accepted draft, it is used instead of a new call; the earliest one wins, so every rerun shows the same draft. A draft that matches on everything but one of those is never reused. A failed attempt is never reused. A draft accepted only after the rewrite is saved under the rewrite prompt's version, so a rerun looks for the first prompt's version first, then the rewrite's. A reused draft is checked by the guardrails again, since its numbers are filled from the sheet each time.
- **A reused draft logs nothing new after tip-off.** It goes through the same `log_ai_moves` as a new one (ADR 0046), which returns rows already saved and logs no new one at or after tip-off.
- **A failed save stops the run's AI step.** If an attempt can't be saved, no more calls are made in that run: an unlogged attempt would make the spending count too low.
- **`fh brain costs`** lists the newest attempts with what each cost, marking estimates and saved drafts, and the totals for reports and previews. It is free and read-only.
- **The table is backed up** (`BACKED_UP`). A backup made before migration 0010 has no attempt log, so the backup code knows the revision each table arrived in (`ADDED_AT`), and such a backup still verifies, restores at its own revision and migrates to head.

## Why
The trace (ADR 0039) and the provider's monthly limit are backups, not the record: the app needs its own count to keep a rerun from paying twice and to show what a report cost. Saving each attempt at once keeps that count close to what was spent. Reusing an accepted draft means a rerun neither pays again nor swaps a good AI report for the engine-only one, and keying the reuse on every input means a new prompt, model or effort always gets a fresh draft.

## Rejected
- **Counting spending per run only.** A rerun would get a fresh $1 each time.
- **Writing the attempts with the `runs` row at the end.** A crash would lose what was spent.
- **A foreign key to `runs`.** That row is written last, or never for a crash.
- **Reusing a draft when only the sheet matches.** A changed prompt or model would never be tried.

## Consequences
- A crash between an attempt and its save, or two runs at once, could still pay once more than counted; the trace and the provider's limit cover that.
- The append-only trigger means deleting a league, or archiving and removing a season (ADR 0021), has to drop this table's rows deliberately, as it already must for `recommendations`. Nothing does either today.
- The scheduled runs make no model calls yet. B2 stamps the run's ID on each attempt from the pipeline, and connects reuse and the cross-run limit there. `fh brain preview` is connected (A6's second step, on top of the prompt manifest, A4, ADR 0045): it saves each attempt as a `preview` row through the graph's attempt hook, shows a matching saved draft for $0, counts earlier previews of the same league and date against its $1 limit before asking, and makes no more calls once a save fails. It saves no report, registry row or grade.
- After the deploy that adds the table, `scripts/readonly-setup.sh` must be rerun so the read-only login can read it.
