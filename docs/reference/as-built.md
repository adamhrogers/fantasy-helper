# As built: what runs today, and how the code is laid out

**Read this when** you are about to change code, the cloud setup or the database and need the map. It was §2 ("What runs today", the leagues table) and §4 of `session-handoff.md` until 2026-11-23, moved so a new session doesn't read it by default. Statuses here were last audited on 2026-11-22; check `git log`, `scripts/gcp-setup.sh show` and `docs/m3-plan.md` before relying on one. A PR that changes the structure should update this file.

## What runs today
- **`fh snapshot`** runs in the cloud: the **Cloud Run jobs** `snapshot-morning` and `snapshot-evening` (ADR 0025, live since 2026-11-14, on the minute at 06:17 and 17:17 Eastern, watched by Healthchecks; [runbooks/scheduled-jobs.md](../runbooks/scheduled-jobs.md)) save raw ESPN and Sleeper public data to R2, and they are the only timer. **The laptop's launchd schedule and GitHub's late schedule were removed on 2026-11-16** (Adam's call, after 3 of the 4 planned on-time runs: 2026-11-15 06:17 and 17:17, and 2026-11-16 06:17; the fourth wasn't waited for). `scripts/snapshot-schedule.sh status` says `not installed` for both jobs, and `snapshot.yml` is a manual **Actions → Snapshot → Run workflow** fallback only. The laptop's own copies in `data/raw/` (git-ignored) run from 2026-11-06 to 2026-11-15; the ones through 2026-11-14 are in R2, and `fh raw upload` sends the rest. **Done by Adam (2026-11-16):** run `fh raw upload`, give the laptop its own R2 key, and set `FH_RAW_STORE=r2` in `.env` ([runbooks/cloud-snapshots.md](../runbooks/cloud-snapshots.md), section 5, steps 2 to 4). A missed snapshot can't be recovered (rule 8): Healthchecks alerts the phone when one doesn't start.
- **`fh ingest`** is run by hand for now. It loads every not-yet-loaded snapshot plus fresh league data into Supabase, takes about 30 seconds, and is idempotent. First live run: 1,100 ESPN players; **all 1,852 active Sleeper players** (the Sleeper league has 142 rostered, all linked to ESPN, and **1,710 free agents**, 889 linked to ESPN and 410 with Sleeper projections); 1,200 games; 9 projection snapshots (8,490 rows); 226 injury changes; full rosters, matchups and transactions for all three leagues.
- **`fh run daily` and `fh run weekly`** run by hand on the laptop against dev. **In the cloud they run every morning against prod** (by hand on the evening of 2026-11-15, on their own since 2026-11-16), as the second and third links of a chain: the 06:17 snapshot starts `daily` only when **every** dataset saved and passed, and `daily` starts `weekly` when it finishes (Cloud Run jobs; ADR 0026, 0028). Each runs ingest first, which also loads box scores and ESPN's lineup for each finished day (yesterday always included, so a Monday still has the Sunday that closed the week), logs every call in the registry, and **saves its report** in the `reports` table. **Since 2026-11-16 the daily report has a "what happened last night" recap for every league, not only the lock-in one** (ADR 0033; see below). By hand they also write local HTML pages (`--open` opens them); `fh run daily --dry-run` saves nothing. A run with a failed league, or that can't finish, exits 3 (the phone was told); warnings alone exit 0. The scheduled jobs add `--require-snapshot-today`: no completion marker from today (written by the snapshot only when everything passed) means they wait, then fail. `fh report open [weekly]` shows the latest saved report; against prod, `scripts/fh-prod.sh report open`.
- **The daily recap (2026-11-16, ADR 0033), built by a side lane beside Phase 2.** Every league's daily report now holds, after any lock-or-pass cards, up to five engine-only cards in that league's own scoring (no model, no migration): the matchup (last night's points for both teams and the matchup so far), his team against the projection, the league's standouts, recent pickups that did well, and what was expected against what wasn't. Code: `engine/recap.py` (pure math, hand-checked tests and properties), `facts/daily.py` (the loader), `facts/projections.py` (projection-as-of, shared with the weekly facts), `reports/recap.py` (the cards; a `BLOCKS` table a later "customize my report" can switch by name). **Totals are counted, not read:** each starter's game from the lineup stored for that day, valued by the league's rules; a day with no stored lineup is "unknown", never zero. **Checked against the platform:** ESPN's own daily points (points leagues) and running category totals (categories leagues); the run warns when they disagree. A categories league has no points, so a game is an index in standard deviations. A lock-in league gets the same cards, and its matchup card shows game scores before locks next to Sleeper's own week score: it gives no total of ours and guesses no locks. A recap that fails never costs the lock calls, and the other way round. Exact-number checks live in hand-built tests (`tests/integration/test_daily_recap.py`), because the recorded fixtures hold only the top 40 players and one lineup for every day, so a totals mismatch run on them means nothing.
- **Supabase dev project**, migrated by hand (`uv run alembic upgrade head`). The **prod project** exists since 2026-11-07 and is migrated to head by the deploy, which runs the `migrate` Cloud Run job and waits for it (first seen 2026-11-15, `migrated an empty database to 0006`; ADR 0027). The migration list is under "Database" below; the newest file in `alembic/versions/` is the head. It holds Adam's user, his three leagues, all snapshot history since 2026-11-06 (loaded on 2026-11-15) and every call the cloud jobs have logged since. Its URL lives in Secret Manager (`fh-database-url`), reached from the laptop only through `scripts/fh-prod.sh`.
- **Google Cloud, as deployed on 2026-11-15:** five Cloud Run jobs on the merged image (`snapshot-morning`, `snapshot-evening`, `migrate`, `daily`, `weekly`), two Cloud Scheduler entries (the snapshots), seven secrets, and the chain's permissions in place (`fh-jobs` may start `daily`, `fh-reports` may start `weekly`). `scripts/gcp-setup.sh show` lists it all. The hand-over has run, by hand on 2026-11-15 and on its own at 06:17 on 2026-11-16.
- **LangSmith tracing** works (`fh doctor` sends a smoke trace). **ntfy run events** reach Adam's phone: every run sends started, steps and success quietly and failures loudly, and it's ops only; product notifications come from the PWA ([runbooks/run-events.md](../runbooks/run-events.md), added 2026-11-06). iPhone notifications needed a settings fix, which is done.
- **GitHub:** `adamhrogers/fantasy-helper`, public. CI runs lint, mypy, contracts, tests on Postgres 17, `alembic check`, and a gitleaks full-history scan. The repository secret `LANGSMITH_API_KEY` is set, and CI's smoke trace passes on `main` (checked 2026-11-06). Since 2026-11-07: the `prod` environment (only `main`; all 8 secrets since 2026-11-14), the `main` ruleset (both CI jobs required, admin bypass), and Dependabot with auto-merge. Every action is pinned to a commit.

## Adam's three leagues (all 10 teams, season 2026-27 = `season 2027`)
| Fixture alias | Platform / format | Adam's team | Key rules |
|---|---|---|---|
| `espn_points` | ESPN, H2H points | team **13** | PTS +1, AST +2, REB +1, STL +4, BLK +4, TO −2, FGM +2, FGA −1, FTM +1, FTA −1, 3PM +1. Daily lineups (`INDIVIDUAL_GAME`). Adds: **0.571 a day** (4 per 7-day matchup). Slots: PG, SG, SF, PF, C, G, F, 3 UTIL, 4 BENCH, 2 IR. |
| `espn_categories` | ESPN, H2H most categories (9-cat) | team **12** | PTS, BLK, STL, AST, REB, TO (reversed), 3PM, FG%, FT%. Adds 1.0 a day. 3 BENCH, 3 IR. |
| `sleeper_points` | Sleeper, points, **lock-in** (`game_mode 1`, confirmed by Adam) | roster **1** | PTS +1, REB +1, AST **+2** (the spec said 4; the settings win), STL +3, BLK +3, TO −2, FGM +1, FGA −0.5, FTM +1, FTA −1, 3PM +0.5; **bonuses +2 at 40 points and +2 more at 50**. Slots: PG, SG, G, SF, PF, F, C, 3 UTIL, 3 BENCH, 2 IR. |

The spec said "friends beta not in Adam's competitive ESPN leagues; possibly the Sleeper league."

## Architecture as built (quick map)

Layers, enforced by import-linter in CI: `cli` → `api | mcp_server` → `pipeline` → `evaluation` → `brain | reports | delivery` → `facts | registry` → `engine | identity` → `storage | adapters` → `observability` → `config` → `domain`. The engine is pure (no storage, adapters or I/O); the brain sees only FactSheets and MCP tools. **A new top-level package must be added to the contracts in `pyproject.toml`.**

| Area | What exists (M0 + M1; M2 additions in the next table) |
|---|---|
| `domain/` | Frozen Pydantic models, UTC-only (`UtcDatetime`). `league.py`: `LeagueRules` (hashed), `ScoringRules` with `bonuses`, ratio `CategoryRule`s (FG%), named `RosterSlot`s (`SLOT_POSITIONS`), `AcquisitionLimits.per_matchup_per_day`. `records.py`: **platform records keyed by each platform's own IDs** (`PlayerKey`, `SourcePlayer`, `RosterEntryRecord`, `MatchupRecord`, `TransactionRecord`, `ProjectionRecord`, `InjuryRecord`, `ScheduledGameRecord`, `RulesRecord`). Also recommendations (tip-off guard), takes, trades, evaluations (timeline points), reports (`ReportDocument`), runs, ports. |
| `adapters/` | `_http.py`: `get_raw` with retries, `secret_headers` (sent, never recorded) and list-valued params. `espn/public.py` (no login), `espn/league.py` (cookies), `espn/mapper.py`; the same three for `sleeper/`. `redaction.py`: the fixture redactor and leak checker. **Mappers are pure functions.** |
| `identity/` | `names.py` (normalization), `matching.py` (pure matcher: override → **name + birth date ±1 day (trade-proof)** → name + team → unique name; birth dates are evidence, never a veto), `crosswalk.py` (`sync_players`, `Resolver`; links are stored by platform IDs, so trades never break them; teams refresh every run), `overrides.py` (manual Sleeper → ESPN links; empty so far). ADR 0018. |
| `storage/` | SQLAlchemy 2.1, Alembic `0001` + `0002`, `crypto.py` (AES-GCM bound to the owner), `raw_store.py` (append-only), repositories: users, leagues, credentials, players, league_data, nba, runs. |
| `pipeline/` | `snapshot.py`, `onboarding.py` (`fh league add`), `fixtures.py` (`fh fixtures record`), `ingest.py`. |
| `observability/` | `logs.py` (structlog with secret redaction), `tracing.py` (LangSmith), `alerts.py` (ntfy). |
| `cli/` | `fh version | keygen | doctor | snapshot | league add/list | fixtures record | ingest | run daily | run weekly`. |
| Empty, waiting | `brain`, `delivery`, `api`, `mcp_server` (docstring only). |

**Added in M2:**

| Area | What exists |
|---|---|
| `engine/` | Pure math: `scoring` (each league's weights and bonuses on the shared box score), `distributions` (projection blended with game logs, spread shrunk to a league prior), `lock_in` (backward induction, plus `week_value` for a week's lock-in value), `head_to_head` (ranks and pairs both teams' starters, ADR 0037), `schedule` (daily lineups, most specific slot first), `valuation`, `win_probability`, `streaming`, `stream_sets` (scored moves and a total for every allowed set, for the daily sheet, ADR 0042), `stream_lineups` (the three lineups each streaming call saves for scoring, ADR 0041), `baselines`, `reconcile`. |
| `facts/` | `lock_in.py`, `weekly.py` (FactSheet v1: banked points, the rest of the week, adds left, `period_mismatch`), `availability.py` (out or suspended players get no season fallback). The saved daily sheet (`DailyFactSheet`, `domain/facts.py`) is built in `pipeline/daily_sheet.py` (ADR 0042). |
| `registry/` | `calls.log_call`: append-only, deduped, tip-off guard. |
| `reports/` | `daily.py` (lock-or-pass cards; in a lock-in league, the opponent-locks card, ADR 0037), `weekly.py`, `head_to_head.py` (the lock-in card both reports share), `html.py` (local pages). |
| `pipeline/` | `daily.py`, `daily_sheet.py` (the saved daily sheet, ADR 0042), `stream_setup.py` (the streaming setup daily and weekly share), `weekly.py`, `lock_calls.py`, `reconcile.py` (the daily check), `retry.py` (`run_with_retries`: retries only failures a retry can fix). |
| `observability/` | `events.py`: `RunEvents` (ops-only ntfy, [runbooks/run-events.md](../runbooks/run-events.md)). |

**Added in M3 (parts 1 and 2):**

| Area | What exists |
|---|---|
| `storage/` | `r2_store.py` (`R2RawStore`: never overwrites, two guards), `migrate.py` (`fh migrate`), `repositories/reports.py` (save, replace on a rerun, latest for a user in one query), `repositories/database.py` (size, and the run lock every writing run takes). |
| `pipeline/` | `raw_upload.py`, `freshness.py` (the completion marker and `--require-snapshot-today`), `morning.py` (when a morning set counts as complete). |
| `adapters/` | `cloud_run.py`: one job starts the next, as its own service account (the morning chain, ADR 0028). |
| `observability/` | `healthchecks.py`: start, success and fail pings; a ping never raises. |
| `cli/` | `_common.py` (`watched`, `crash_guard`, `REPORTED_EXIT` = 3), `_runs.py` (retries, one ending per run, `start_next`), `report.py` (`fh report open`, `fh report grades`), `raw.py`, plus `fh migrate`. |
| Outside `src/` | `Dockerfile` (one image for every job), `.github/workflows/deploy.yml | container.yml | snapshot.yml`, `scripts/gcp-setup.sh | gcp-secrets.sh | fh-prod.sh | healthchecks-setup.sh`, and `scripts/jobs.conf`, the one table of jobs that Cloud Scheduler, the chain's permissions and Healthchecks are all set from. `tests/unit/test_workflows.py` and `test_scripts.py` hold the workflow, the scripts and that table to each other. |
| `evaluation/` | Scores the engine's saved lock-or-pass, streaming and matchup-odds calls (ADR 0041). `metrics.py`: the rules, the bootstrap and the summary, with no database access. `grader.py`: loads the calls, box scores, rules and matchups. `fh report grades` (`cli/report.py`) prints the results from a read-only transaction. Nothing is saved. Saved grades come in M6. |
| `brain/` (M4, PR A1) | The app's only route to Claude (ADRs 0038 to 0040). `pricing.py`: the dated price table. `budget.py`: the spending limit for one run. `gateway.py`: the checks, attempts, costs and the trace rule. `live.py`: the only place that creates a Claude client. `check.py` and `cli/brain.py`: `fh brain check`, one paid call on made-up data. **PR A2 (built, not merged):** `graph.py`, the `baseline` LangGraph graph (write through the gateway, then measure shape and unknown candidate ids; the graph runs with tracing off so only the gateway's attempts are traced); `draft.py`, the made-up sheet and prompt; `recording.py`, the allowlist redactor and check for a recorded reply; `domain/drafts.py`, `ReportDraft`. `fh brain draft` shows one draft, NOT CHECKED; `fh fixtures record --draft` records one redacted reply. Nothing is saved to the database and no report uses it yet. |
| Still empty | `mcp_server` (M4). |

**Added in M3 (part 4, the phone app):** none of it is Python and none of it is under `src/`, so the import contracts don't apply; `web/` has its own checks (`.github/workflows/web.yml`).

| Area | What exists |
|---|---|
| `web/` | Vite 8, React 19, TypeScript, `vite-plugin-pwa` (`injectManifest`). `src/config.ts` (the three build variables, checked), `src/api/` (`schema.d.ts` generated from the committed `web/openapi.json`; `client.ts`: the token goes in a header, nothing is called without one, errors are `unauthorized \| forbidden \| network \| server`), `src/auth/` (password sign-in; the emailed code behind `VITE_SIGN_IN_WITH_CODE`), `src/lib/freshness.ts` (is the newest report from today in the user's time zone), `src/components/` (cards render by a generic shape: an unknown kind is a plain card), `src/sw.ts` (the service worker: precache and navigation only, no runtime caching, so nothing signed-in is stored). `public/_headers` (CSP by pattern, cache rules), `wrangler.jsonc` (an assets-only Worker named `fantasy-helper`), `.node-version` (24), `build-id.ts` (the footer's build code is a hash of the app's sources). 82 tests (Vitest, jsdom). ADR 0009, Update 2026-11-16. |
| `.github/workflows/web.yml` | PR-only, for `web/**`: install, regenerate the API types and fail on drift, typecheck, lint, test, build, check `dist/`, dry-run the Worker deploy. Not a required check. Dependabot's npm PRs for `/web` merge themselves once this check passes (ADR 0024, Update 2026-11-23). |

**Report lane C, the weekly points chart (built 2026-11-23; not on `main` until its PR merges):**

| Area | What exists |
|---|---|
| `domain/` | `totals.py`: `RunningTotals` → `TeamTotals` → `TotalsPoint(day, actual, projected)`, validated (actual before projected, the same days for both teams, exactly one team the user's). `Card.chart` (only the weekly matchup card has one), `FactSheet.running_totals`, `FactSheet.banked_checks` (`FactTotalCheck`: our banked points next to the platform's). |
| `engine/` | `running_totals.py` (pure: the series from banked and projected points per day, starting at 0 the day before the week); `schedule.WeekProjection.points_by_day`. |
| `facts/`, `pipeline/`, `reports/` | `facts/weekly._banked_by_day`; `pipeline/weekly._running_totals` (no chart for lock-in, categories, a finished day with no stored lineup, or every value zero); `reports/weekly`: the `weekly-mismatch` card, only when a banked total differs from the platform's by more than `DAY_TOLERANCE`; `reports/html.py` draws the chart's numbers for `fh report open`. |
| `web/` | `src/components/PointsChart.tsx` and `src/lib/chart.ts` (plain SVG, no chart library; `--series-me` blue, `--series-them` red; the day buttons are the x axis). |

## Database (Supabase Postgres; every table has RLS on with no policies)
- **0001:** `users`, `leagues`, `platform_credentials` (encrypted), `runs` (run log).
- **0002:**
  - `players` and `player_external_ids` (the crosswalk; `match_method` is primary | name_team | name_unique | override | unmatched)
  - `nba_games` (ESPN game ID, scoring period, tip UTC, standard team codes)
  - `league_settings_versions` (new row only when the rules' hash changes)
  - `teams`, and `roster_entries` (one snapshot per league per local date)
  - `matchups` (detail JSONB: daily points for ESPN, per-player weekly points for Sleeper)
  - `transactions` (items keep platform IDs; resolve through the crosswalk when reading)
  - `projection_snapshots` (unique `raw_key`) and `projection_rows` (per-game stats JSONB, `games`, `game_date` for per-game rows)
  - `injury_observations` (changes only)
- **0003:** `player_game_stats` (box scores, one typed `REAL` column per stat, ADR 0022), `raw_loads`, typed projection columns, read-path indexes.
- **0004:** `recommendations` (append-only; a trigger refuses UPDATE and DELETE).
- **0005:** `fact_sheets` (append-only) and `league_player_values` (replaced each run), the read models (ADR 0020).
- **0006:** `reports` (one row per league, kind and date; replaced on a rerun with its first id kept; deleted with its league or user; ADR 0026).
- **0007:** `users.auth_user_id`, `push_subscriptions` (ADR 0029). Prod has it.
- **0008:** `reports.notified_at`, nullable (ADR 0030): the push has been sent for this report. Prod has it.
- **0009:** `game_locks` (ADR 0034): the games the user says they locked in a lock-in league, from the app's one-tap button. User-made data, kept apart from the registry; the lock-button PR merged 2026-11-28, and the deploy migrates prod first. Lock-in v2 (ADR 0037) stores the opponent's locks here too.

## Raw store layout
`<source>/<dataset>/<YYYY-MM-DD>/<HHMMSSffffff>Z.json.gz` plus a `.meta.json` sidecar, under `data/raw/` on the laptop and at the top of the R2 bucket `fantasy-helper-raw` (the same keys and bytes in both, ADR 0023). League data lives under the dataset `leagues/<league_id>/<name>`. A morning set that saved and passed in full also writes a small marker under `fh/snapshot_complete/` (ADR 0028). Never overwrite.
