# ADR 0055: Rewrite rates come from the attempt log

**Status:** Accepted · 2026-12-25 · builds on ADRs 0011, 0044, 0047 and 0052

## Decision
- **Each attempt saves why it was rejected and which rules judged it** (migration 0012): `rejections`, the guardrail problems by kind (`{}` when it passed, `NULL` when no answer was checked), and `rules_version`. Only kinds and counts, never the problem's text. Attempts saved before this stay `NULL`.
- **`guardrails.RULES_VERSION` is changed by hand** when a change could pass or reject a different draft. A test holds the file's hash, so no edit gets through without someone deciding.
- **Two rates, over the newest 21 drafted reports** (about a week of three leagues), counted by `evaluation/rewrites.py`. A drafted report is one league in one run where Claude was called. **Rewritten:** the first draft that was checked failed. **Fell back:** no draft was accepted, whatever the reason, so the engine's report stood.
- **The count restarts** when the setup, model, effort, first prompt or rules change.
- **The daily run warns when a rate reaches its limit:** 11 rewritten or 3 fallen back. It's the first warning in the run's notification. It doesn't repeat while the rate stays there, or hovers: the rate must have been under its limit for the 7 runs before. The exception is Monday, which repeats it while the rate is still at its limit. Whether a warning was sent isn't saved, so this is what catches one that got lost (a failed send, a crash).
- **Mondays,** the run's notification ends with the past 7 days in one line.
- **`fh report rewrites`** shows the rates by week, league and reason. It is under `report` so `scripts/fh-prod.sh` can run it on the real reports.
- Previews and reused drafts aren't counted.

## Why
Adam wants to follow how often the models rewrite, and to hear when it passes a threshold. A rising rate means the prompt or a rule needs work, and a fallback costs him Claude's words. The attempt log already had every attempt, but the reasons were only in the job's logs, and nothing said which rules a draft was judged by, so a stricter rule would have looked like a worse model.

The limits are a first guess, to be revisited after two weeks of real mornings. If a third of drafts are normally rewritten, 11 of 21 by chance is about a 1 in 20 event in any one window.

## Rejected
- **A LangSmith dashboard.** It holds single attempts, not reports, and it's another place to look.
- **Saving each warning sent.** Another table to stop a repeat, when a weekly reminder does the job.
- **A chart in the phone app.** The main screen is losing noise, and this is about runs, not about the user's team.
- **The guardrail file's hash as the version.** A comment would restart the count.
- **Percentages as limits.** With a handful of reports after a change, one rewrite would cross them.

## Consequences
- A league Claude was never called for saves no attempt, so it isn't a counted fallback: no key, the spending limit, or an unsent trace or failed save that stopped the calls for the leagues after it. A LangSmith outage can therefore count as one fallback when three reports lost their words. Neither is an accepted draft that came too late to use. Each still warns that morning, as before.
- A change to the rewrite prompt alone doesn't restart the count.
