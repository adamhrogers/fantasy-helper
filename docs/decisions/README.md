# Decision log

One short entry per architecture choice: what was decided, why, and what was rejected (spec: Observability and code quality). Entries are never deleted; a reversed decision gets a new ADR that supersedes the old one.

**When to write one:** for choices that are expensive to reverse, or that someone will later ask "why?" about. Smaller decisions live in the doc they affect: a runbook, the architecture, the roadmap. Run-level retries, for example, are in `docs/runbooks/run-events.md`, not an ADR.

**How an ADR changes after it's accepted** (the common practice, which this log follows):
- **The decision is reversed:** write a new ADR, and change the old one's status line to "Superseded by NNNN". Nothing else in the old one changes.
- **The decision holds but grows or gets clearer:** add a dated **Update** section at the bottom of the same ADR, as 0003 and 0011 have. The original text stays as written.
- **Typos and broken links:** just fix them.

Git keeps every version of every ADR (`git log -p docs/decisions/0011-*.md`), and this index shows each one's current status.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-python-langgraph-langsmith.md) | Python, with LangGraph and LangChain for agents and LangSmith for tracing | Accepted · 2026-10-15 (decided in the spec) |
| [0002](0002-ports-and-adapters-with-linted-layers.md) | Ports and adapters, with layers enforced by import-linter | Accepted · 2026-10-16 |
| [0003](0003-one-read-only-mcp-server.md) | One read-only MCP server over our own data model | Accepted · 2026-10-15 (decided in the spec) |
| [0004](0004-code-computes-models-argue.md) | Code computes, models argue | Accepted · 2026-10-16 |
| [0005](0005-append-only-evidence.md) | Append-only evidence: versioned inputs, an insert-only registry and a tip-off guard | Accepted · 2026-10-16 |
| [0006](0006-supabase-postgres-from-day-one.md) | Supabase Postgres from day one | Accepted · 2026-10-19 (changed from the spec) |
| [0007](0007-configuration-homes-and-encrypted-credentials.md) | Where configuration lives, encrypted credentials and row-level security | Accepted · 2026-10-19 |
| [0008](0008-fastapi-on-cloud-run.md) | FastAPI on Cloud Run as the phone app's backend | Accepted · 2026-10-19 |
| [0009](0009-pwa-vite-react.md) | Phone app as a PWA built with Vite, React and TypeScript | Accepted · 2026-10-19 |
| [0010](0010-defer-batch-api.md) | Defer the Batch API | Accepted · 2026-10-25 (changed from the spec) |
| [0011](0011-ntfy-for-ops-alerts.md) | ntfy for ops alerts, separate from product push | Accepted · 2026-10-25 |
| [0012](0012-public-repo-with-redacting-recorder.md) | Public repository with a redacting fixture recorder | Accepted · 2026-10-19 |
| [0013](0013-gradable-takes.md) | Gradable takes: direction, horizon and conviction | Accepted · 2026-10-19 |
| [0014](0014-timelines-from-snapshots.md) | Timeline graphs computed from stored snapshots | Accepted · 2026-10-19 |
| [0015](0015-native-structured-outputs.md) | Native structured outputs: always `method="json_schema"` | Accepted · 2026-10-25 (the M0 check) |
| [0016](0016-espn-direct-http.md) | Call ESPN's API directly; use espn-api only as a reference | Accepted · 2026-11-06 (changed from the spec) |
| [0017](0017-raw-zone-and-interim-snapshots.md) | Raw snapshots on the laptop until M3; ingest loads from them | Accepted · 2026-11-06 |
| [0018](0018-identity-by-name.md) | Match players across platforms by name, conservatively | Accepted · 2026-11-06 |
| [0019](0019-espn-trades-from-activity-feed.md) | Every league trade comes from ESPN's activity feed | Accepted · 2026-11-06 (for the trade tracker, P9) |
| [0020](0020-read-models-and-latency.md) | Low-latency reads: computed ahead, few tools, same region | Accepted · 2026-11-06 |
| [0021](0021-storage-budget-and-season-archive.md) | Storage budget: Postgres holds the current season, R2 keeps everything | Accepted · 2026-11-06 |
| [0022](0022-one-box-score-for-every-league.md) | One box score for every league; leagues differ only in their rules | Accepted · 2026-11-06 |
| [0023](0023-cloud-snapshots-on-r2.md) | Cloud snapshots: GitHub Actions on Eastern time, raw store on R2, overlap before cutover | Accepted · 2026-11-06 |
| [0024](0024-dependencies-update-themselves.md) | Dependencies update themselves: Dependabot PRs that merge once CI passes | Accepted · 2026-11-07 |
| [0025](0025-timed-jobs-on-cloud-run.md) | Timed jobs run on Cloud Run Jobs, started by Cloud Scheduler | Accepted · 2026-11-14 |
| [0026](0026-reports-saved-and-built-in-the-cloud.md) | Reports are saved, and built in the cloud every morning | Accepted · 2026-11-15 |
| [0027](0027-operating-the-prod-database.md) | Operating the prod database: migrate on deploy, secrets per process, two accounts | Accepted · 2026-11-15 |
| [0028](0028-the-morning-is-a-chain.md) | The morning is a chain: snapshot, then daily, then weekly | Accepted · 2026-11-15 |
| [0029](0029-the-phone-apps-api.md) | The phone app's API: a service that checks every token itself, with its own account and secrets | Accepted · 2026-11-16 |
| [0030](0030-push-the-report-jobs-tell-the-phone.md) | Push: the report jobs tell the phone, once, after a report is saved | Accepted · 2026-11-22 |
| [0031](0031-backups-in-a-locked-bucket.md) | Backups in a locked bucket of their own: one file per table, classified in code, restored and checked by a drill | Accepted · 2026-11-23 |
| [0032](0032-a-database-login-that-can-only-look.md) | A database login that can only look: `fh_readonly`, `fh sql`, and the setup that keeps its password out of sight | Accepted · 2026-11-16 |
| [0033](0033-the-daily-report-says-what-happened-in-every-league.md) | The daily report says what happened in every league, in that league's own scoring | Accepted · 2026-11-16 |
| [0034](0034-locks-come-from-the-user.md) | Locks come from the user: a one-tap "I locked this" is data in its own table, never a call | Accepted · 2026-11-23 |
| [0037](0037-lock-in-v2-the-opponents-locks-and-the-matchup.md) | Lock-in v2: the user taps the opponent's locks too, lock-in leagues get a real mid-week chance to win, and a head-to-head card pairs both teams' starters | Accepted · 2026-11-29 (stages 1 and 2 of 3) |
| [0038](0038-one-gateway-with-limited-attempts.md) | One gateway to Claude, with at most two attempts, validated answers and a locked-down client | Accepted · 2026-11-29 |
| [0039](0039-a-trace-failure-means-no-ai-draft.md) | A trace failure means no AI draft: the answer is thrown away, the cost kept, and the gateway stops | Accepted · 2026-11-29 |
| [0040](0040-spending-limits.md) | Spending limits: a price table, a worst-case reservation before each call, and a limit per run | Accepted · 2026-11-29 |
| [0041](0041-how-the-engines-saved-calls-are-scored.md) | How the engine's saved calls are scored: against the simple choice, from what was known at the time; streaming calls save the lineups that needs, and no grades are saved yet | Accepted · 2026-11-29 |
| [0042](0042-saved-daily-sheets-include-scored-move-combinations.md) | Saved daily sheets include scored move combinations: up to six moves chosen for variety, an unrounded total for every allowed set, and the stored row's ID | Accepted · 2026-11-30 |
| [0043](0043-the-ai-chooses-moves-but-cant-change-locks.md) | The AI chooses moves but can't change locks: moves only from the sheet, gains computed by code, lock-or-pass calls always added by code, and confidence is low, medium or high | Accepted · 2026-11-30 |
| [0044](0044-number-checks-use-placeholders.md) | Number checks use placeholders: the AI types no number, name or team, code fills them from the sheet, one fresh rewrite, then the engine-only report | Accepted · 2026-11-30 |
| [0045](0045-prompts-and-setups-ship-inside-the-package.md) | Prompts and setups ship inside the package: template files with a hashed, versioned manifest; setups name roles and prompts, config maps roles to models | Accepted · 2026-11-30 |
| [0046](0046-ai-and-engine-calls-have-separate-rows.md) | AI and engine calls have separate rows: `ai:{setup}:{date}:{engine key}`, logged once before tip-off, graded one producer per pass, an AI move counted once a week | Accepted · 2026-11-30 |
| [0047](0047-the-attempt-log-and-draft-reuse.md) | The attempt log and draft reuse: one append-only row per attempt, spending counted across reruns, a matching accepted draft reused for free | Accepted · 2026-11-30 |
| [0048](0048-the-daily-report-logs-the-engines-moves.md) | The daily report logs the engine's moves under the weekly keys, built in one place, and both runs break ties by player ID | Accepted · 2026-12-07 |
| [0049](0049-mcp-tools-are-passed-in-from-above.md) | MCP tools are passed in from above: one in-process, read-only FastMCP server, one query per call in a read-only transaction, code sets the user and leagues, capped JSON | Accepted · 2026-12-07 |
| [0050](0050-evaluate-move-runs-the-engine-on-a-live-week.md) | `evaluate_move` runs the engine on a live week: `load_weekly` once per league per 15 minutes, scored by `project_week` exactly as the engine does, read-only, refuses lock-in and categories leagues | Accepted · 2026-12-07 |
| [0051](0051-the-weekly-run-values-every-rostered-player.md) | The weekly run values every rostered player, so tool cards for rivals show this week's value; no new query, no migration | Accepted · 2026-12-07 |
| [0052](0052-the-ai-step-runs-after-the-engines-work-is-committed.md) | The AI step runs after the engine's work is committed, so it can never cost a report | Accepted · 2026-12-22 |
| [0053](0053-ci-skips-docs-and-runs-tests-in-parallel.md) | CI skips the Python checks for docs, and runs the tests in parallel | Accepted · 2026-12-24 |
| [0054](0054-the-daily-report-carries-the-main-screens-numbers.md) | The daily report carries the numbers the main screen draws, in one typed object (`reports.screen`, migration 0011); whichever run comes first logs the chance to win | Accepted · 2026-12-24 |
| [0055](0055-rewrite-rates-come-from-the-attempt-log.md) | How often Claude's drafts are rejected is counted from the attempt log, with a warning at a limit; `RULES_VERSION` says which guardrails judged a draft | Accepted · 2026-12-25 |
| [0056](0056-one-screen-per-league-is-the-app.md) | One screen per league is the app: the Today and This Week tabs, the side by side card and the Monday notification are gone, and the weekly report is still built for Claude's tools | Accepted · 2026-12-25 |
| [0057](0057-a-leagues-calls-are-held-when-its-data-fails-a-check.md) | A league whose data fails a check gets its recap but no calls, no forecast and no Claude draft that day, and the report says why | Accepted · 2026-12-25 |
| [0058](0058-player-news-from-espns-news-feed.md) | Player news comes from ESPN's public feed (RotoWire's notes), fetched by the daily run only for players with something new, saved raw first, and never able to stop a run | Accepted · 2026-12-25 |
| [0059](0059-the-app-opens-on-its-last-report.md) | The app opens on its last report, and the server is kept awake | Accepted · 2026-12-28 |
| [0060](0060-ratballs-projections-are-saved-before-anything-reads-them.md) | RatBall's and DARKO's projections for the ESPN leagues' teams are saved raw once a day, after the reports, before anything reads them | Superseded by 0062 · 2026-12-28 |
| [0061](0061-rest-of-season-adds-in-every-league.md) | Rest of season adds, in every league | Accepted · 2026-12-28 |
| [0062](0062-ratballs-daily-file-is-saved-outside-the-snapshot-set.md) | RatBall's daily file (its projections and DARKO's, every player) is saved raw once a morning, outside the snapshot set, so it can never stop a report | Accepted · 2026-12-28 |
| [0063](0063-day-to-day-players-are-marked-down.md) | Day to day players are marked down 24% in the week ahead | Accepted · 2026-12-28 |
| [0064](0064-a-matchup-can-be-recalculated-on-request.md) | A matchup can be recalculated on request, after locks or without games a player will miss | Accepted · 2026-12-31 |
| [0065](0065-out-players-count-at-their-chance-of-playing.md) | Players who are out count at their chance of playing | Accepted · 2026-12-31 |
| [0066](0066-who-may-not-play-and-how-it-could-end.md) | The app shows how a matchup could end, and who may not play | Accepted · 2026-12-31 |
| [0067](0067-claudes-own-add-of-the-day.md) | Claude's own add of the day, one a league, made before it hears the user's takes and logged beside the numbers' pick. Switched off | Accepted · 2026-12-31 |
| [0068](0068-the-chat-looks-up-reasons.md) | The chat looks up reasons, not only numbers: `get_player_outlook` (news, teammates who may not play, what he is worth from here on) and `get_rest_of_season` (my roster and the best free agents, ranked); neither shows the user's takes | Accepted · 2026-12-31 |
| [0069](0069-a-lock-in-weeks-final-comes-from-the-standings.md) | A lock-in week's final comes from Sleeper's standings, and its score is never shown during the week | Accepted · 2026-12-31 |
| [0070](0070-the-chance-to-win-is-widened-by-how-far-finals-land.md) | The chance to win and the range of finals are widened by how far finals really land, learned from each league's finished weeks | Accepted · 2026-12-31 |
| [0071](0071-carter-makes-its-own-call-first.md) | In the chat, Carter makes its own call before it reads the user's message or takes, then argues both sides; its adds are logged, with their own spending limits. | Accepted · 2026-12-31 |
| [0072](0072-a-check-every-15-minutes-saves-lineups-at-tip-off.md) | A check every 15 minutes saves Sleeper's lineups at tip-off, and starts the evening snapshot | Accepted · 2026-12-31 |
| [0073](0073-the-chat-in-the-app.md) | The chat with Carter is in the app, for the owner, behind the `FH_CHAT` switch (off); the app asks how far an answer got, so a dropped connection loses nothing; the agent is called Carter wherever the app said Claude | Accepted · 2026-12-31 |
| [0074](0074-numbers-are-worked-out-again-when-news-breaks.md) | A league's numbers are worked out again when a player's status or a lineup changes; new suggestions are logged and graded apart from the morning's | Accepted · 2026-12-31 |

## Template

```markdown
# ADR NNNN: Title

**Status:** Proposed | Accepted | Superseded by NNNN · YYYY-MM-DD

## Decision
## Why
## Rejected
## Consequences   (optional)
```
