# M3, the rest: a phased plan

**Written:** 2026-11-15. **Trimmed 2026-11-23**, when Phases 0 to 4 were done and merged and their detail moved to [archive/m3-plan-phases-0-4.md](archive/m3-plan-phases-0-4.md). **For:** whichever session picks M3 up next, on any model. **Read first:** [session-handoff.md](session-handoff.md) (how we work, what exists), then this. Read only the status table unless you are working on Phase 5.

**M3 is done (2026-11-29).** The results are under [How M3 finished](#how-m3-finished-2026-11-29). Every design choice below was made on purpose and has its reason next to it. Don't re-decide them without a new fact; if a fact has changed, say so, change the plan in the same PR, and carry on.

## Status (update this table in every PR)

| Phase | What | Status |
|---|---|---|
| **0** | Finish part 2's rollout: leagues in prod, history loaded, first chained morning | **Done 2026-11-16.** The chain ran on its own at 06:17 (snapshot, `daily`, `weekly` all succeeded by 06:20) |
| **1** | End the snapshot overlap: retire launchd and the GitHub schedule | **Done 2026-11-16**, laptop steps included (PR #19). Cloud Run is the only timer |
| **2** | Part 3: the API on Cloud Run, sign-in checked, reports served | **Done 2026-11-16** (PRs #26, #28; ADR 0029). `scripts/api-smoke.sh` passes against the live service. Its first run found two things, both fixed: Cloud Run answers `/healthz` itself (the route is `/livez`), and a bare `postgres` user in the API's database secret made every signed-in call fail (`gcp-secrets.sh` now refuses it) |
| **3** | Part 4: the phone app | **Done 2026-11-22** (PR #32). Live on Cloudflare Workers at a `workers.dev` address and on Adam's Home Screen. Not yet checked: that an update arrives (deploy twice, watch the "new version" bar) and the offline copy |
| **4** | Part 5a: push ("your report is ready") | **Done 2026-11-23** (PR #38, ADR 0030; migration 0008). Deployed, and a real push reached Adam's iPhone. Adam's steps: [runbooks/phone-app.md](runbooks/phone-app.md) Part 3 |
| **5** | Part 5b: backups, locks, loose ends, the exit test | **Both PRs merged.** The lock button (PR #42, merged 2026-11-28; the lane row below; decision 9, ADR 0034) and the backups (PR #43, merged 2026-11-29; ADR 0031): `storage/backup.py`, `fh backup run \| verify \| restore`, the table classification and its tests, a round trip through two real databases, the `backup` job (09:17 Eastern, account `fh-backup`), `scripts/backup-drill.sh`, [runbooks/backups.md](runbooks/backups.md), the raw bucket's lock list (checked against `pipeline/snapshot.py`), tabled review items 8 and 9 closed, and the 60% and 80% size-warning tests. **Adam's steps are in the runbook, in order** (Cloudflare bucket, lock, lifecycle and token; `gcp-setup.sh infra`; two secrets; merge; `schedule`; `healthchecks-setup.sh`; first run; drill; raw bucket locks). **The backup schedule is paused since 2026-11-29** (Adam; the runbook says how to resume). **The exit test passed, 2026-11-29** ([results](#how-m3-finished-2026-11-29)) |
| **Lane** | The daily "what happened" cards for every league (decision 8; ADR 0033), engine only | **Merged 2026-11-16** (PR #27). The lock button (decision 9) is merged (the last row); lock-in v2's stages 1 and 2 are merged and stage 3 is tabled (ADR 0037) |
| **Lane** | Adam's report fixes from reading them on the phone (roadmap, "Direction: reports that read well on the phone") | A and B **merged and deployed 2026-11-23** (PR #39). C (a points chart on the weekly overview) **merged 2026-11-29** (PR #46; no migration; it adds a typed `chart` to the card, so the API schema and `web/` changed). D (a day-by-day planner with injured-reserve returns and one injury source read as history) is not started and isn't in M3's "done when". It is planned with Adam before any code, and recorded in the roadmap |
| **Lane** | The one-tap lock button (decision 9; roadmap, "Telling the app a player is locked"; ADR 0034) | **Merged 2026-11-28** (PR #42). Migration 0009 (`game_locks`), `PUT`, `DELETE` and `GET /v1/locks`, the button on a lock-or-pass card; the daily run skips locked players and the weekly overview counts a lock at its score. **No pass button** (Adam, 2026-11-23): not tapping is the pass. Lock-in v2 (ADR 0037): **stage 1 merged (PR #45):** a tap per game for the opponent's starters on the daily report, his week total and a real mid-week chance to win (with the untold count) in the weekly overview and the daily card, and an end-of-week check against Sleeper's final (silent when it matches). **Stage 2 merged 2026-11-29 (PR #47):** the head-to-head card in both reports. **Stage 3 is tabled (Adam, 2026-11-29)** and isn't part of M3. It is split into 3A (lock slots and forecast fixes), 3B (whole-roster lock calls) and 3C (start/sit calls and evening updates); the plan was approved 2026-11-29 (ADR 0037) |

Phases 2 to 5 are one branch and one PR each, merged by Adam, because the deploy runs only from `main`.

## How to use this plan

1. **Check the status table against reality before trusting it.** `git log origin/main --oneline -10`, `gh pr list`, `scripts/gcp-setup.sh show`. A session can end between a merge and a doc update.
2. **Start each phase by restating its plan to Adam in a few lines and waiting for "go".** He approves plans before code, and approves every commit, push, PR and installed job separately ([session-handoff.md](session-handoff.md), "How we work").
3. **Check each outside fact the phase depends on before building on it.** The ones Phase 5 rests on are in [Outside facts](#outside-facts-checked-2026-11-15), read from the vendors' own docs. Vendor dashboards and flags change; a five-minute re-read is cheaper than a wrong build.
4. **Stop and ask** when a step would touch prod data in a way this plan doesn't name, when a secret would have to pass through the chat, or when a "Decision for Adam" below is still open and the phase needs it.
5. **End each phase** by updating the status table, the handoff's "Where things stand" and "What's next", the roadmap's M3 status and the runbook the phase touched, in the same PR as the code.

**Every code phase (2 to 5) rolls out in the same order,** because the deployer can update what exists but never create it, and a merge that touches `src/` deploys within minutes:

1. **Before merging, from the PR's branch:** `scripts/gcp-setup.sh infra`. It only adds (accounts, empty secrets, placeholder jobs or the service, permissions).
2. **Adam fills every new secret** with `scripts/gcp-secrets.sh <name>`. A deploy that mounts a secret with no value fails.
3. **Merge.** The deploy builds the image, updates the snapshot jobs, runs any new migration against prod and waits for it, then moves the report jobs and the service. Watch it (`gh run watch`), and read the migration's line in the `migrate` job's log.
4. **After the first deploy,** if the phase added a scheduled job: `scripts/gcp-setup.sh schedule`, then Adam runs `scripts/healthchecks-setup.sh`.
5. **Check with commands that only read** (`scripts/gcp-setup.sh show`, executions lists, job logs), then update the docs.

Part 2 went this way on 2026-11-15 and its first deploy passed without a fallback.

---

## How M3 finished (2026-11-29)

- **Laptop closed: passed** (Adam's report: the reports have been running while the laptop was closed). The cloud logs show the morning jobs completing every day from 2026-11-24 to 2026-11-29.
- **Broken run: passed.** With Adam's go, `weekly-2b278` ran with an empty raw store. It made three attempts, logged `Weekly run failed` (no complete morning snapshot) and exited with code 3 after about 7 minutes. A normal run, `weekly-t26sj`, then succeeded in about 90 seconds. Neither run logged a failed send. The app logs an error when ntfy refuses an alert and a warning when Healthchecks refuses a ping, and both are set up on this job, so both services accepted them. **Not checked:** the alert showing on the phone, the `weekly` check going down and back up on the Healthchecks site, and the failed row in the run log.
- **Restore drill: passed earlier** (Adam ran it; the date isn't recorded). It wasn't repeated after the broken run, which changes neither the saved backups nor the restore code.
- **Setup: done.** Adam confirmed that the raw bucket's locks cover the prefixes in [the runbook](runbooks/backups.md), and paused the `backup` check in Healthchecks along with the schedule.
- **Not all on one day:** the plan below asked for that. The laptop-closed and drill results are from earlier, as Adam reported them, and weren't repeated.

## Phase 5 (part 5b): backups, locks, loose ends, the exit test

**Goal:** the registry has a copy outside Supabase, the history can't be deleted with a leaked key, and M3's three exit tests pass. Branch `m3-part5-ops`.

### Decision for Adam

- **Backups get their own bucket and their own key.** Today the snapshot jobs and the report jobs share one R2 token. Backups hold users, league rows, the registry and credential ciphertext; the job that reads the public internet shouldn't be able to read or delete them. **Recommended:** bucket `fantasy-helper-backups`, its own token, a lock rule that forbids deleting or overwriting anything for 30 days, and a lifecycle rule that removes backups after 35. About ten minutes in Cloudflare.

### Decisions (ADR 0031 in this PR, extending ADR 0021)

- **A backup is one gzipped JSON-lines file per table, plus a manifest** (row counts, a checksum per file, the migration revision, the app version), under `<date>/<time>/`. Every table is read inside one `REPEATABLE READ` transaction, so the files agree with each other even while a run is writing. *Why:* about a hundred lines of code we can test, readable with any tool, and no Postgres client in the image that has to match Supabase's server version. *Rejected:* `pg_dump` (a version-matched binary in the image, and Supabase's own roles and extensions in every dump); Supabase's paid backups ($25 a month).
- **Every table is classified in code as backed up or rebuildable, and a test fails on a table that's neither.** Backed up now: `users`, `leagues`, `platform_credentials`, `recommendations`, `fact_sheets`, `reports`, `push_subscriptions`, `runs`, and, a correction made while building it (ADR 0031), `game_locks`, `league_settings_versions`, `players`, `player_external_ids`, `nba_games` and `projection_snapshots`: their ids are random and the registry points at them (projection rows reload from raw under the restored snapshot ids). Everything else rebuilds from raw with `fh ingest`. Takes, grades and feedback join the list when they exist. When unsure about a table, back it up: a small table costs nothing.
- **On its own clock, not on the chain:** a `backup` job at 09:17 Eastern (after the morning's calls are logged), started by Cloud Scheduler (the third entry, still inside the free tier), watched by Healthchecks, running as its own account `fh-backup`. A backup shouldn't depend on the pipeline it protects having worked that day.
- **A restore drill is part of done.** `scripts/backup-drill.sh` starts a throwaway Postgres ([reference/engineering-notes.md](reference/engineering-notes.md)), migrates it, loads the newest backup, and compares counts and checksums with the manifest. `fh backup restore` refuses a database that isn't empty or whose name has neither `scratch` nor `test` in it.

### Build

1. `storage/backup.py` (export and restore, typed both ways), `fh backup run | verify | restore`, the table classification and its test, a round-trip integration test.
2. The `backup` job: `jobs.conf`, `deploy.yml`, `gcp-setup.sh` (account, two secrets for the backup bucket's key), `healthchecks-setup.sh` picks it up.
3. **Bucket lock on the raw bucket's public prefixes** (Adam, in Cloudflare; indefinite): `espn/season/`, `espn/players_projections/`, `espn/game_logs/`, `espn/pro_schedule/`, `espn/athletes/`, `sleeper/state/`, `sleeper/players/`, `sleeper/projections_season/`, `sleeper/projections_week/`, `fh/snapshot_complete/`. **Never `espn/leagues/` or `sleeper/leagues/`:** a friend who leaves must be deletable (ADR 0023). A rule on `espn/` would cover both, so it's one rule per dataset. Check the list against `pipeline/snapshot.py` first.
4. **The items tabled from PR #4's review:** 8 and 9 (a reused once-a-day result) are partly answered by ADR 0028, which reads a reused file's saved validity; re-read both against `pipeline/morning.py`, then close them or fix what's left. 6, 7, 10 and 12 stay tabled unless `raw_upload.py` or the R2 store is touched.
5. **Database size:** the 60% and 80% warnings already exist (`pipeline/ingest.py`). Confirm one appears in a daily run's summary by lowering the threshold in a test, not in prod.
6. `runbooks/backups.md`; the handoff (where things stand, what's next), the roadmap, accounts-and-secrets, architecture §5.5.

### The exit test (M3's "done when")

1. **Laptop closed.** After Phase 1, shut the laptop the night before. In the morning: the notification, both tabs current, four green checks in Healthchecks (`backup` is the fifth, paused while the schedule is).
2. **A deliberately broken run.** This one breaks nothing real: it points one `weekly` run at an empty raw store, so its freshness gate finds no marker, retries twice, and fails before touching the database.

```bash
gcloud run jobs execute weekly --region us-east4 --update-env-vars=FH_RAW_STORE=local --wait
```

   Expect, over about 8 minutes: two "retrying" notes, a loud `Weekly run failed` on the prod topic ("this morning's snapshot isn't saved yet, after 3 attempts"), a failed execution, a failed row in the run log, and Healthchecks' `weekly` check down. Then start `weekly` by hand (`gcloud run jobs execute weekly --region us-east4 --wait`) and watch the check come back up.

3. **A backup restores.** `scripts/backup-drill.sh` prints matching counts. It uses the newest saved backup, so it works while the schedule is paused, until the last backup expires.

**Done when** (as planned; see "How M3 finished" for what happened): all three pass on the same day, the status table above says so, and the roadmap marks M3 done.

---

## After M3

- **Chat comes early (Adam, 2026-11-15).** It is M4b in the roadmap, about Nov 25, a third lane. From this plan it needs: the API's pattern (a signed-in route; Phase 2), the app's Chat tab (Phase 3), and the Claude and LangSmith keys in the cloud with a spend cap (below). Nothing in Phases 2 to 5 needs to change for it, but **keep the app's card rendering generic** (Phase 3, item 3): it is also what lets reports be customized per person later.
The dates in roadmap v0.5 assumed M3 would end on 2026-11-12. It won't end before about 2026-11-23, so everything after it moves. Roadmap v0.6 has the new dates; they are a proposal until Adam confirms them.

- **A smarter weekly planner, and a buddy that knows how leagues work (Adam, 2026-11-16).** Planning the week day by day (when to make each add, injured players' returns, the add limit as a budget) and teaching the chat the leagues' mechanics. It is engine and facts work with no files shared with the app or the API, so it can run as a lane beside Phases 3 to 5. It is **not** one of M3's phases. See the roadmap's direction of that name.
- **M4 can start beside Phase 3.** Its lane A (the LLM gateway, the baseline graph, guardrails, the MCP server) lives in `brain/` and `mcp_server/` and touches nothing the phone app does. Running it as a second session is the difference between a beta around 2026-12-06 and one around 2026-12-12; the hard stop is 2026-12-15.
- **Before M4 writes its first model call,** the cloud jobs need two secrets they don't have: the Claude key (`fh-anthropic-api-key`, with a spend limit set in the Console) and the LangSmith key (rule 3: every model call is traced, and today only CI and the laptop have that key). Both go into Secret Manager for `fh-reports`, not into GitHub's `prod` as the older setup runbook says.
- **Before M7:** a domain (see Phase 3), a custom email sender for Supabase Auth, the tenancy test extended to every new route, and a database role for the API that can't touch tables it doesn't serve (today it connects as the owner, like the jobs; fine for one user, worth narrowing before friends' logins are in the database).

## Decisions waiting on Adam

| # | Decision | Recommended | Needed by |
|---|---|---|---|
| 1 | The new dates, and whether M4's lane A runs in parallel | Parallel, beta about 2026-12-06 | Now |
| 2 | Workers static assets instead of Pages | **Workers. Decided 2026-11-16 (Adam)** | Phase 3 |
| 3 | A domain before the app's first deploy | **Not now (Adam, 2026-11-16): use `workers.dev` for now.** Buy one before the beta (friends' sign-in emails need it); until then, moving means reinstalling the app and turning notifications on again | Phase 3, again before M7 |
| 4 | Weekly overview notifies on Mondays only | Yes | Phase 4 |
| 5 | A separate, locked bucket for backups | Yes | Phase 5 |
| 6 | Google Cloud's project ID and number show in the public deploy logs (GitHub prints environment variables; the repo itself doesn't hold them) | Accept: they identify, they don't grant, and deploys are tied to this repo, branch and workflow. To hide them anyway, store them as `prod` secrets instead of variables | Any time |
| 7 | Where the smarter weekly planner goes (roadmap, "Direction: a smarter weekly planner") | **Decided 2026-11-16 (Adam): start now.** The smallest piece is built (PR 21: the report says who each day's count left out and why); the day-by-day planning stays beside M4 | Done for the first piece |

## Decisions waiting on Adam, added 2026-11-16

| # | Decision | Recommended | Needed by |
|---|---|---|---|
| 8 | Where the daily "what happened" cards go (roadmap, "Direction: a daily report that says what happened in each league") | Engine-only cards (league standouts, pickups, his team against projections, his day's points against his opponent's) as a lane beside Phases 3 to 5, before M4's brain | **Decided 2026-11-16 (Adam): yes, as a lane beside Phase 2.** Built the same day: every league's daily report has the cards, checked against the platform's own daily totals (ADR 0033) |
| 9 | Move the one-tap "I locked / I passed" button from M5 to right after the app's first deploy | Yes: without it, a lock card can recommend a player already locked | **Decided yes and built 2026-11-23, as a lock button only (no pass button: not tapping is the pass, Adam).** ADR 0034 |

## Outside facts (checked 2026-11-15)

Read from each vendor's own documentation on that date. Re-read the one a phase leans on before building.

| Fact | Where | Used in |
|---|---|---|
| R2 bucket locks: per prefix, by age, date or indefinitely, up to 1,000 rules, and they outrank lifecycle rules; changing them needs a token that can edit bucket settings, which ours can't | developers.cloudflare.com/r2/buckets/bucket-locks | Phase 5 |

The other facts Phases 0 to 4 rested on are in [archive/m3-plan-phases-0-4.md](archive/m3-plan-phases-0-4.md).
