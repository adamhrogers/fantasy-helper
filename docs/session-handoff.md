# Session handoff: what a new session needs, and nothing more

**Last updated:** 2026-12-24. Every session reads this file, so it stays short (aim for under 15 KB): where things stand, how we work with Adam, what's next, and where to look for the rest. The 72 KB version (dated findings, the architecture map, data-source facts, engineering gotchas, session history) was split on 2026-11-23; nothing was deleted, it moved ([the index below](#5-where-to-look-for-the-rest)).

The repo is **public**, so nothing here is secret or personal. League names and IDs, the owner's email, the Supabase project ID and the ntfy topic live in `.env` and the database. `uv run fh league list` shows the leagues. Keep specific players and leagues out of the docs; record the general idea.

**Keeping this file short:** end a PR by updating "Where things stand" and "What's next", not by appending a "Found on <date>" entry. A dated finding goes in [archive/handoff-log.md](archive/handoff-log.md); a fact about the code goes in [reference/](reference/); a decision goes in an ADR.

---

## 1. The project in one paragraph

A fantasy basketball assistant for Adam (customer one), then a friends beta, then a paid launch for 2027-28. Every morning it sends a short briefing to his phone, with specific moves tuned to each league's own scoring, built on his own takes (a watchlist of beliefs), and it **grades every call it makes** against a baseline, all season. It doubles as a portfolio case study (deployment strategist; "the Blitzy pattern scaled down": an orchestrator with specialized agents and validation). The source spec is *Fantasy Basketball Helper: Product Spec* (2026-10-15, 25 pages; it lives outside the repo).

**Core principles** (never broken; the rules are in CLAUDE.md):
- **Code computes every number; models only argue.** The engine makes candidate moves with expected values; LLMs read a FactSheet, select, explain and challenge; guardrails reject ungrounded numbers.
- **Evidence over opinion.** Every call is logged before tip-off and never edited; inputs are versioned snapshots; grades come later, against a baseline.
- **Adapters isolate platforms.** ESPN's API is unofficial; when it changes, only `adapters/espn/` changes.

**The long-term goal (Adam, 2026-11-15):** the daily and weekly reports are the first deliverable, not the finish line. The main thing he wants is **a chat buddy he can talk to all the time**, about players, moves and his own opinions, that remembers what he tells it. The data we collect and his opinions are what it works from, and the grading loop keeps it honest. He asked for the chat **as early as it logically fits**, so it is phased as **M4b** (a third lane). He also wants reports **customizable per user** as a direction, not now: keep the app drawing reports generically from their cards. See "The buddy" and "Direction: reports shaped by each user" in [roadmap.md](roadmap.md). Don't build chat before M4's tool server and brain exist, and don't let it write to the call log: opinions become confirmed, gradable takes.

## 2. Where things stand

The live status table for M3 is the one in [m3-plan.md](m3-plan.md); this is the summary. Check it against reality (`git log origin/main --oneline -10`, `gh pr list`) before trusting either: a session can end between a merge and a doc update.

| Milestone | Status |
|---|---|
| M0 Foundation, M1 Data spike, pre-M2 review | **Done, merged** (PRs #1, #2; latency ADR 0020, storage and season archive ADR 0021) |
| M2 Scoring, weekly overview, Sleeper lock-in | **Done, merged** (PR #3). One box score for every league (ADR 0022); the engine's scoring is checked against both platforms; lock-in v1, the weekly overview with FactSheets, the daily reconciliation |
| M3 Phone app + delivery | **Done 2026-11-29.** Phases 0 to 4 are merged: Cloud snapshots on Cloud Run (ADR 0025); the morning chain `snapshot` → `daily` → `weekly` (ADRs 0026 to 0028); the API (ADR 0029); the phone app in `web/`, live on Cloudflare Workers and installed on Adam's iPhone (ADR 0009); push, "your report is ready" (PR #38, ADR 0030; a real push reached Adam's iPhone 2026-11-23); the daily "what happened" cards for every league (ADR 0033); report readability A and B (PR #39); report lane C, the weekly points chart (PR #46). **Phase 5's two PRs are merged:** the one-tap lock button (PR #42; ADR 0034) and the backups with the raw bucket's lock (PR #43; ADR 0031; Adam's ordered steps are in [runbooks/backups.md](runbooks/backups.md)). **The daily backup is paused since 2026-11-29** (Adam's call; [how to resume](runbooks/backups.md#paused-since-2026-11-29)). **The exit test passed and M3 is done, 2026-11-29** |
| M4 Daily report + registry | **In progress.** The engine's call grader is merged (PRs #50 and #51; ADR 0041); Adam checked its production results by hand on 2026-11-30, and they came out clean. Lane A ([m4-plan.md](m4-plan.md)): A1, the Claude gateway and `fh brain check`, is merged (PR #56; ADRs 0038–0040), and Adam's made-up call (`fh brain check`, run by hand on 2026-11-30) came out clean. A5, saved daily sheets with scored moves, is merged (PR #57; ADR 0042). A2 (the `baseline` LangGraph graph, `ReportDraft`, `fh brain draft` and `fh fixtures record --draft`) is merged (PR #58). A3 (guardrails, one rewrite, the engine-only fallback, `fh brain bad-drafts` and `fh brain preview`; ADRs 0043 and 0044) is merged (PR #59). The first real-data preview ran on 2026-12-10 (after A6), rerun included: it cost $0.0193, then $0. A4 (the prompt manifest and the `baseline` setup, `fh brain setup`; ADR 0045) is merged (PR #60). A6 (the attempt log, AI registry rows, spending across reruns, `fh brain costs`, and `fh brain preview` connected to them; ADRs 0046 and 0047; migration 0010) is merged (PR #61, 2026-12-01). A7 (the read-only MCP tool server, five tools, `fh brain tools`; ADR 0049) is merged (PR #68, 2026-12-07). A8 (`evaluate_move`, which scores add/drop moves with the engine on a live week; ADR 0050) is merged (PR #69). The weekly run values every rostered player, so rival cards show this week's value (ADR 0051). Lane B: B1, the engine's moves in the daily report without AI (ADR 0048), is merged (PR #67, 2026-12-07). B2, Claude in the morning report (ADR 0052), is merged and deployed (PR #81, 2026-12-24). **Next: check the first cloud report with Claude's words (due 2026-12-25), then the rest of lane B**. How often Claude's drafts get rejected is tracked, with a phone warning (ADR 0055, migration 0012; its own PR, on top of the redesign's step 2); revisit its limits after two weeks of real mornings |
| M5 to M8, P9 to P12 | See [roadmap.md](roadmap.md) for the order. **Its dates are not deadlines (Adam, 2026-11-29):** no shortcuts or cut scope to hit them, including the old Dec 15 hard stop |

**What runs today, in five lines** (the detail and the exact names are in [reference/as-built.md](reference/as-built.md)):
- Cloud Run jobs started by Cloud Scheduler save raw ESPN and Sleeper data to R2 at 06:17 and 17:17 Eastern; the 06:17 one starts `daily`, which starts `weekly`, each building and saving its report in prod (Supabase Postgres). Healthchecks watches every job; run events (ops only) reach the phone through ntfy.
- The API (`fh serve`, Cloud Run) serves saved reports to the signed-in phone app; push is sent by the report jobs after they commit.
- Dev is the laptop plus a Supabase dev project; prod is reached from the laptop only through `scripts/fh-prod.sh` and the read-only login ([runbooks/read-only-access.md](runbooks/read-only-access.md)).
- Adam's laptop schedule is gone (2026-11-16): Cloud Run is the only timer, and a missed snapshot can't be recovered (rule 8).
- Parallel lanes are in their own sessions and branches (lock-in v2's stage 3 is **tabled**; its three sessions are idle, and 3B's worktree holds unfinished, uncommitted code). Look at `gh pr list` and `git worktree list` before starting anything that might overlap.

## 3. How we work with Adam

- **Plans first, explicit approval for anything big or outward-facing.** He reviews plans and says "go for it" before code. **Every installed background job was explicitly approved** ("Install it"). Commits, pushes and opening PRs don't need his approval. Ask with a short question and buttons; don't assume. A go-ahead covers every step to a finished PR ([CLAUDE.md](../CLAUDE.md), "Done means"), and nothing past it: not prod, a background job or the next task.
- **One branch and one PR per milestone** (`m0-foundation`, `m1-data-spike`), merged into `main` **by Adam**. **M3 is the exception: one branch and PR per part** (`m3-part3-api`, …), because the deploy and `prod` work only from `main`.
- **Commit footer:** `Co-Authored-By:` with the name of the model doing the work, as the session's own instructions give it. **PR body footer:** `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. After opening a PR, use the app's PR tools (get_status / bind) and offer Auto-fix.
- **Never tell Adam to `git checkout <branch>` for a branch a session's worktree holds** (it failed twice, 2026-11-16): git allows a branch in one folder at a time, and sessions keep their branches checked out in `.claude/worktrees/`. Run `git worktree list` before giving any branch command. Give `git fetch && git checkout --detach origin/<branch>` (always works) and `git checkout main` to go back, release your own worktree's branch with `git checkout --detach` before handing it over (commit from there with `git push origin HEAD:<branch>`), and prefer steps that need no checkout at all.
- **Prod secrets are read only by Adam's own commands.** On 2026-11-15 the app's permission check refused `scripts/fh-prod.sh doctor` from Claude's session. Listing jobs, policies, run history and job logs with `gcloud` works and is how the cloud's state gets checked; anything that reads a secret's value is Adam's to run, or to allow.
- **Secrets never pass through chat.**
  - Keys are generated straight into `.env` without being printed.
  - ESPN cookies are typed at `fh league add`'s hidden prompt.
  - GitHub secrets are set by Adam with `gh secret set`.
  - Scripts that touch real league data print **structure and counts only**, never member names.
- **Style he likes:** plain language, concise, step-by-step for anything he has to do by hand, with commands in their own fenced `bash` blocks. He asks "what is X?" questions; answer them directly. He isn't attached to specific tools and accepts reasoned recommendations.
- **He wants the reasoning and the honest state:** what was verified, what wasn't, and false alarms called false alarms.
- **Code reviews go on GitHub** (Adam, PR #3): post the findings as inline review comments on the PR, fix them all, reply on each comment with the fixing commit and its test, then resolve the threads. He merges once the threads are resolved and CI is green.
- **Live data has context** (Adam, 2026-11-06): reason with dates and the matchup week as a whole; games in progress today aren't final. Don't fit a rule to data that isn't consistent; say it doesn't fit (that's how lock detection got parked).
- **Matches are silent, mismatches get their own card** (Adam, 2026-11-23): when our totals agree with the platform's, a report says nothing; when they don't, it's a card with both numbers.
- **Parallelism:** parallel sessions are fine once a plan is approved. M4's brain work (`brain/`, `mcp_server/`) shares no files with M3's phone app (`web/`, `api/`, `delivery/`), so it runs beside it.
- **Mind the usage limit** (2026-11-23): every session carries its starting context on every turn, so read only what the task needs ([CLAUDE.md](../CLAUDE.md), "Keep sessions cheap").

## 4. What's next

**The plan is [m3-plan.md](m3-plan.md).** Start at its status table; read the rest only for the phase you're working on.

1. **M3 is done (2026-11-29).** Results: [m3-plan.md](m3-plan.md), "How M3 finished". The logs show no failed alert or Healthchecks ping; nobody has confirmed them on the phone or the Healthchecks site. Not yet seen, and not part of "done": a lock-button tap in the live app. Backups are paused, and the saved ones expire 35 days after they're made.
2. **Tabled, not part of M3:** lock-in v2's stage 3 (3A, 3B and 3C; Adam, 2026-11-29: "a down-the-line kind of thing"). Stages 1 and 2 are merged (PRs #45 and #47). The approved plan stays at the end of ADR 0037. Don't restart it unless Adam asks. Report lane D (a day-by-day planner) is not started and isn't in M3's "done when"; it is planned with Adam before any code ([roadmap.md](roadmap.md)).
3. **M4 is in progress, then M4b** (the brain, the tool server, the chat buddy): [m4-plan.md](m4-plan.md). A1 to A6 are merged (A6: PR #61, 2026-12-01); the read-only login can read its table (checked 2026-12-21). Adam's first real-data `fh brain preview` ran on 2026-12-10 and worked, rerun included ($0.0193, then $0); results in [m4-plan.md](m4-plan.md), A6. `fh run weekly`'s first run on a database that's behind loads weeks of snapshots in one transaction: stopping it throws all of it away, so let it finish. A7, the read-only tool server (ADR 0049), is merged (PR #68, 2026-12-07). A8, `evaluate_move` (ADR 0050), is merged (PR #69), and rival players are valued for the tool cards (ADR 0051). B1 (engine moves in the daily report, ADR 0048) is merged (PR #67, 2026-12-07); once it's deployed, the daily report shows "Engine plan" move cards in points leagues with adds left, and the weekly overview finds the same rows. The grader (ADR 0041) is merged, and Adam checked its production results by hand on 2026-11-30 (clean). A1's made-up call was run by hand on 2026-11-30 (clean). B2 (Claude in the daily report, ADR 0052) is merged and deployed (PR #81, 2026-12-24); turning it off, and what its warnings mean: [runbooks/ai-reports.md](runbooks/ai-reports.md).
4. **The app redesign** (approved 2026-12-24, five PRs, in its own session): one screen per league instead of the Today and This Week tabs. Step 1, league names, types and player photos, is merged (PR #86). Step 2, the daily run saving what the new screens draw (ADR 0054), is merged (PR #91). Step 3, the points screen behind a "Try the new look" link (`web/src/look/`), is merged (PR #93). Step 4, the lock-in and categories screens behind the same link, is merged (PR #96). Step 5, the switch, is its own PR (ADR 0056): the league screens are the whole app, and the two tabs, the side by side card and the Monday notification are gone.

**Open items that still stand** (the long version, with context, is "Open items" and "Left from M2" in [archive/handoff-log.md](archive/handoff-log.md)):
- **ESPN matchup periods:** map `scheduleSettings.matchupPeriods` to scoring days before the All-Star break (February). Until then a period that started before this calendar week is flagged (`period_mismatch`) with no banked points or win probability.
- **Before M7 (friends beta):** a domain, a custom email sender for Supabase Auth (the built-in one reaches only organization members, 2 emails an hour), the tenancy test extended to every new route, and a database role for the API that can't touch tables it doesn't serve.
- **P9:** categories-league valuation; ESPN activity-feed trades. **P11:** season rollover to the R2 archive; storage levers in ADR 0021 if the 60% size alert fires.
- **Q6:** how fast projections react to injuries; analyze `projection_rows` against `injury_observations` once a few weeks of snapshots exist.
- **R2 security:** each machine has its own R2 key; Phase 5 adds the bucket lock on the **public** prefixes only (league data must stay deletable for a beta friend who leaves; ADR 0023).
- **Tabled review items** from PR #4 (6, 7, 10, 12) wait until `raw_upload.py` or the R2 store is touched.
- **Dependabot:** the first security PR is still to be seen, to confirm the major-version `ignore` doesn't apply to security updates (ADR 0024).

## 5. Where to look for the rest

Read the one you need, not all of them. Use `grep -n '^#' <file>` for a big file's headings, then read only the section you need.

| If you are… | Read |
|---|---|
| About to change code, the cloud setup or the database, and need the map (modules, tables, what runs where, Adam's three leagues' rules) | [reference/as-built.md](reference/as-built.md) |
| Working on lock-in calls, lineups or slots | [reference/lock-in-rules.md](reference/lock-in-rules.md) |
| Touching `adapters/`, ingest or the raw snapshots (ESPN and Sleeper facts) | [reference/data-sources.md](reference/data-sources.md), and `docs/spikes/m1-data-sources.md` for the full write-up |
| Running tests, needing a local database, recording fixtures, writing a migration, or on this Mac (Homebrew, uv, gcloud paths), or stuck on something odd | [reference/engineering-notes.md](reference/engineering-notes.md) |
| Working on Phase 5, or checking what's done | [m3-plan.md](m3-plan.md) |
| Planning milestones, or on the buddy and report directions | [roadmap.md](roadmap.md) |
| Asking "how is X designed?" | [architecture.md](architecture.md) (by section) |
| Asking "why did we decide X?" | `docs/decisions/` (list it, search for the topic, read that one ADR; never read them all) |
| Turning Claude's part of the morning report on or off, or finding out why it is missing | [runbooks/ai-reports.md](runbooks/ai-reports.md) |
| Doing a rollout or operating something | `docs/runbooks/` |
| Looking for a dated finding, an old plan or session history | [archive/handoff-log.md](archive/handoff-log.md) (the old handoff: milestone detail, "Found on <date>", session history) and [archive/m3-plan-phases-0-4.md](archive/m3-plan-phases-0-4.md) (the finished phases) |
| Explaining the project to Adam without jargon | [plain-english-guide.md](plain-english-guide.md) |

**Old section numbers:** a "§N" in an older doc means the one-file handoff. §2 and §4 are now [reference/as-built.md](reference/as-built.md), §3 is this file, §5 is [reference/data-sources.md](reference/data-sources.md), §6 is [reference/engineering-notes.md](reference/engineering-notes.md), and §7 and §8 are in [archive/handoff-log.md](archive/handoff-log.md).
