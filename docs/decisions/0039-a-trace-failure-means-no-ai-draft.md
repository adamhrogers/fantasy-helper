# ADR 0039: A trace failure means no AI draft

**Status:** Accepted · 2026-11-29 · builds on ADR 0004 and the rule that every model call is traced

## Decision
- **If a model call cannot be traced, its answer is thrown away.** The gateway checks tracing before each attempt (a key and a working client; a conflicting LangSmith setup counts as not ready and makes no call). After the attempt it waits up to 15 seconds for delivery and proves it: the root run and at least one model run were started in this attempt; every run that was started was also posted and finished; nothing was dropped from the send queue; no error from LangSmith; at least one 2xx answer to a request that carried runs; and nothing is still waiting. Anything less is `TRACE_FAILED`.
- **Each attempt has its own client and its own HTTP session,** with the environment ignored and redirects refused. A redirect or a `409` (already exists) on a run request is a failure; LangSmith's own code would swallow a `409`. A `404` on the multipart route is neutral, because the client falls back to the batch route, and that answer is the one counted.
- **The attempt runs in a fresh context,** so an outer `@traceable` function or LangChain run in the caller can't adopt our runs and send them to another client or project.
- **Settings the client would read from the environment are pinned:** the queue size, the workspace header, the failed-traces folder (none) and daemon send threads. The generated API clients are never used for delivery (a test forbids it).
- **Limit:** the send threads are daemons, so a hung send does not keep the process open, but it may still be in flight when the process ends. The 15-second wait is bounded; the send itself is not cancelled.
- **The attempt keeps its real outcome and its real cost.** The money was spent, so the budget still counts it. Only the answer is discarded.
- **The gateway then stops.** Once a trace has failed, later calls return `HALTED` without contacting Claude, so a broken trace is not repeated across a whole run.
- **Reports still work.** Code writes the facts and the numbers; an AI draft is an addition. A day with no draft is a worse report, not a missing one.

## Why
Every call must be graded and audited later. An answer with no trace is one nobody can check, and the rule is that none exist. LangSmith's own flush returns quietly on a hang or a dropped request, so "no error" is not proof; delivery has to be checked from the evidence above.

## Rejected
- **Using the answer anyway and logging a warning.** It breaks the rule exactly when something is wrong with the trace.
- **Retrying the call until the trace works.** It spends more money on a problem a retry will not fix.
- **Stopping the whole report.** The report does not depend on a draft.
