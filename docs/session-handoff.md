# Session handoff: what a new session needs, and nothing more

**Last updated:** 2026-11-29. Every session reads this file, so it stays short (aim for under 15 KB): where things stand, how we work with Adam, what's next, and where to look for the rest. The 72 KB version (dated findings, the architecture map, data-source facts, engineering gotchas, session history) was split on 2026-11-23; nothing was deleted, it moved ([the index below](#5-where-to-look-for-the-rest)).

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
| M3 Phone app + delivery | **Phases 0 to 4 done and merged.** Cloud snapshots on Cloud Run (ADR 0025); the morning chain `snapshot` → `daily` → `weekly` (ADRs 0026 to 0028); the API (ADR 0029); the phone app in `web/`, live on Cloudflare Workers and installed on Adam's iPhone (ADR 0009); push, "your report is ready" (PR #38, ADR 0030; a real push reached Adam's iPhone 2026-11-23); the daily "what happened" cards for every league (ADR 0033); report readability A and B (PR #39); report lane C, the weekly points chart (PR #46). **Phase 5's two PRs are merged:** the one-tap lock button (PR #42; ADR 0034) and the backups with the raw bucket's lock (PR #43; ADR 0031; Adam's ordered steps are in [runbooks/backups.md](runbooks/backups.md)). The exit test is next, in [m3-plan.md](m3-plan.md) |
| M4 to M8, P9 to P12 | See [roadmap.md](roadmap.md) v0.6 (dates re-baselined 2026-11-15, **proposed, waiting on Adam**). Friends beta about **Dec 8**, which depends on running M4's brain work and the chat (M4b) as lanes beside the phone app; hard stop **Dec 15** |

**What runs today, in five lines** (the detail and the exact names are in [reference/as-built.md](reference/as-built.md)):
- Cloud Run jobs started by Cloud Scheduler save raw ESPN and Sleeper data to R2 at 06:17 and 17:17 Eastern; the 06:17 one starts `daily`, which starts `weekly`, each building and saving its report in prod (Supabase Postgres). Healthchecks watches every job; run events (ops only) reach the phone through ntfy.
- The API (`fh serve`, Cloud Run) serves saved reports to the signed-in phone app; push is sent by the report jobs after they commit.
- Dev is the laptop plus a Supabase dev project; prod is reached from the laptop only through `scripts/fh-prod.sh` and the read-only login ([runbooks/read-only-access.md](runbooks/read-only-access.md)).
- Adam's laptop schedule is gone (2026-11-16): Cloud Run is the only timer, and a missed snapshot can't be recovered (rule 8).
- Parallel lanes are in their own sessions and branches (the Phase 5 exit test; lock-in v2; report lane D, not started). Look at `gh pr list` and `git worktree list` before starting anything that might overlap.

## 3. How we work with Adam

- **Plans first, explicit approval for anything big or outward-facing.** He reviews plans and says "go for it" before code. **Every commit, push, PR and installed background job was explicitly approved** ("Commit it", "Install it"). Ask with a short question and buttons; don't assume. Approval doesn't carry over to the next action.
- **One branch and one PR per milestone** (`m0-foundation`, `m1-data-spike`), merged into `main` **by Adam**. **M3 is the exception: one branch and PR per part** (`m3-part3-api`, …), because the deploy and `prod` work only from `main`. Commits within a branch are made at checkpoints he approves.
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
- **Parallelism:** sub-agents and parallel sessions are fine once a plan is approved. M4's brain work (`brain/`, `mcp_server/`) shares no files with M3's phone app (`web/`, `api/`, `delivery/`), so it runs beside it.
- **Mind the usage limit** (2026-11-23): every session carries its starting context on every turn, so read only what the task needs ([CLAUDE.md](../CLAUDE.md), "Keep sessions cheap").

## 4. What's next

**The plan is [m3-plan.md](m3-plan.md).** Start at its status table; read the rest only for the phase you're working on.

1. **Finish M3: Phase 5.** Both PRs are merged: the one-tap lock button (PR #42, ADR 0034; a tap on the real app against the live API is not yet seen) and a nightly backup to its own locked bucket with a restore drill, bucket locks on the public raw prefixes, tabled review items 8 and 9 closed and the size-warning tests (PR #43, ADR 0031); **Adam's steps, in order, are in [runbooks/backups.md](runbooks/backups.md)**. The exit test (laptop closed, a deliberately broken run, a restore) is what's left. In its own session and branch.
2. **Lanes beside it** (own sessions): lock-in v2 (ADR 0037; rules in [reference/lock-in-rules.md](reference/lock-in-rules.md)). Stage 1 (the opponent's locks) is merged (PR #45). Stage 2 (a read-only head-to-head card) is built, 2026-11-29; check `gh pr list` for its PR. Stage 3 is approved (end of ADR 0037), in three sessions: **3A** lock slots and forecast fixes (plan first; builds once Adam approves it and stage 2 merges), **3B** whole-roster calls (core in new engine files first), **3C** start/sit calls and evening updates (plan first; builds once Adam approves it and 3A and 3B merge). Report lane C is merged (PR #46); lane D (a day-by-day planner) is not started and is planned with Adam before any code ([roadmap.md](roadmap.md), "Direction: reports that read well on the phone").
3. **M4 and M4b** (the brain, the tool server, the chat buddy): [roadmap.md](roadmap.md). **Before M4's first model call**, the cloud jobs need the Claude key (with a spend limit set in the Console) and the LangSmith key in Secret Manager for `fh-reports`, not in GitHub's `prod` as the old setup runbook says (rule 3: every model call is traced).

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
| Doing a rollout or operating something | `docs/runbooks/` |
| Looking for a dated finding, an old plan or session history | [archive/handoff-log.md](archive/handoff-log.md) (the old handoff: milestone detail, "Found on <date>", session history) and [archive/m3-plan-phases-0-4.md](archive/m3-plan-phases-0-4.md) (the finished phases) |
| Explaining the project to Adam without jargon | [plain-english-guide.md](plain-english-guide.md) |

**Old section numbers:** a "§N" in an older doc means the one-file handoff. §2 and §4 are now [reference/as-built.md](reference/as-built.md), §3 is this file, §5 is [reference/data-sources.md](reference/data-sources.md), §6 is [reference/engineering-notes.md](reference/engineering-notes.md), and §7 and §8 are in [archive/handoff-log.md](archive/handoff-log.md).
