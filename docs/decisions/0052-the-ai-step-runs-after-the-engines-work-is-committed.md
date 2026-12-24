# ADR 0052: The AI step runs after the engine's work is committed

**Status:** Accepted · 2026-12-22 · builds on ADRs 0038 to 0040, 0043 and 0046 to 0048

## Decision
- **The daily run commits the engine's calls and reports first, then asks Claude** (`pipeline/brain_report.py`, called from `fh run daily`). The page, the push and the run's log come after, built from whatever report each league ended with.
- **One league at a time.** A draft saved for exactly these inputs is used for $0 (ADR 0047); otherwise the writer runs. An accepted draft is saved in one short transaction that checks tip-off again, logs the AI's rows (ADR 0046) and replaces the report under the same ID. If any part fails, all of it rolls back.
- **Whatever goes wrong, the engine's report stands.** The step never raises and never fails the run: each league without the words is a warning, by reason and count only. A draft whose picks can't all be logged before tip-off isn't shown at all.
- **Off unless asked for:** `--ai`, or `FH_DAILY_AI`. Only the cloud's daily job sets it. The prod environment's `FH_DAILY_AI` variable turns it off there. A dry run never calls Claude.
- **One gateway for the whole step,** so the $1 limit covers every league and every rerun of the date, and a trace that isn't sent or an attempt that isn't saved stops the calls for the leagues after it.
- **A deadline.** The step gets 10 minutes, or less when the engine's retries used up the job's 30, always leaving 3 for the rest. The gateway starts no attempt that couldn't finish, and send its trace, in time.
- **Each pick is saved with its lineups** (`engine.stream_lineups.choice_lineups`): no move, the pick, and the engine's move at the same rank from the same roster. Where the engine made fewer moves the baseline is no move; where its move can't be made from the AI's roster there is no baseline, and the grader says so. The choice of baseline is ADR 0046's.
- **The report:** a summary, the picks marked "AI pick" with the case against and the confidence word, one "Engine plan" card listing the moves Claude left out, then the engine's other cards in their order. Lock-or-pass cards gain a sentence marked "Claude:" and change in no other way. A pick's card shows its logged row's numbers.
- **Only `fh-reports` can read the two new secrets, and only the daily job is given them.**

## Why
A model call can take minutes, be refused, or never come back. Holding the engine's transaction open for it would keep the pipeline's lock and could lose the lock-or-pass calls, which have deadlines. Committing first makes the fallback the default state rather than something to rebuild. The switch is off by default because the laptop's `.env` holds both keys: running the daily report by hand must not start costing money. A streaming call saved without lineups can never be graded and is never edited, so they had to be there from the first morning.

## Rejected
- **Calling Claude inside the engine's transaction,** for the reasons above.
- **A separate Cloud Run job.** It would need its own place in the chain, a second push or a delayed one, and the week's facts loaded again.
- **Turning it on whenever a key is set.** See the switch, above.
- **Showing the picks that did get logged when others were too late.** The words describe the whole choice, so a part of it could mislead.

## Consequences
- The weekly run starts up to 10 minutes later than before. Its late alert is at 08:00.
- For a few minutes the app can show the engine's report before Claude's replaces it. The push is sent after.
- A deploy fails if either new secret is empty, so they are filled before the merge ([runbooks/ai-reports.md](../runbooks/ai-reports.md)).
