# Fantasy Helper: working guide

**Starting a new session?** Read only what the task needs, from "Where to look" below. Where the project stands is at the top of [docs/roadmap.md](docs/roadmap.md), under "Where things stand"; read just that section, then check it against `git log origin/main --oneline -10` and the open PRs.

A fantasy basketball assistant: a daily report and weekly plan with specific moves, tuned to each league's scoring, built on the user's own takes, and graded on every call it makes. Read [PRODUCT.md](PRODUCT.md) before planning a feature or changing what a report says, [DESIGN.md](DESIGN.md) before changing `web/` or a report's words, and [SECURITY.md](SECURITY.md) before touching sign-in, the API, secrets, permissions, logs or league data. Before changing anything structural, read the relevant part of `docs/architecture.md` (system design) and `docs/roadmap.md` (milestones and current status), and the one ADR in `docs/decisions/` that covers it (search for the topic; don't read them all).

## Commands

```bash
uv sync                                   # install
uv run pytest -n auto                     # tests, one worker per core (DB tests need FH_TEST_DATABASE_URL; leave -n off for one file)
uv run ruff check . && uv run ruff format .
uv run mypy                               # strict
uv run lint-imports                       # architecture contracts
uv run alembic upgrade head               # migrate DATABASE_URL
uv run alembic revision --autogenerate --rev-id 0002 -m "..."   # new migration
uv run fh doctor                          # check config, encryption, DB, tracing, alerts, R2
uv run fh snapshot                        # save today's raw public data (Cloud Run jobs, twice a day)
uv run fh raw upload [--dry-run]          # copy local raw snapshots to R2 (never overwrites)
uv run fh watch                           # save Sleeper's lineups and update the leagues where something changed (the cloud runs it every 15 minutes, ADRs 0072, 0074); needs a database
uv run fh ingest                          # load leagues + snapshots into the database (idempotent)
uv run fh migrate                         # bring DATABASE_URL's schema to head (the deploy runs this in the cloud)
uv run fh report open [weekly]            # show the latest report saved in the database
uv run fh report check                     # look at the saved daily report as the app gets it: ranges and real photos (ADR 0054); free, read-only
uv run fh report grades [--calls] [--live]  # score the engine's saved calls (ADR 0041); read-only, saves nothing
uv run fh report rewrites [--weeks N]     # how often Claude's drafts were rejected, and why (ADR 0055); free, read-only
uv run fh brain costs [--limit N]         # what each model attempt and preview cost, and the totals (ADR 0047); free, read-only
uv run fh brain tools [TOOL] ['{json}']   # list the read-only MCP tools, or run one on the owner's leagues (ADR 0049); free, no model
uv run fh serve                           # the phone app's API (Cloud Run runs this; needs DATABASE_URL and FH_SUPABASE_URL)
uv run fh openapi > web/openapi.json      # the API's committed schema (a test fails when it drifts)
cd web && npm ci                          # the phone app: install (Node 24 per web/.node-version; npm 11 per packageManager)
cd web && npm run dev                     # run it locally; needs web/.env.local (copy web/.env.example)
cd web && npm run typecheck && npm run lint && npm test && npm run build   # what web.yml runs on a PR
cd web && npm run e2e                     # open the built app on made-up data and check every league and tab (needs FH_TEST_DATABASE_URL)
cd web && npm run gen:api                 # regenerate src/api/schema.d.ts after web/openapi.json changes (CI fails on drift)
uv run fh run daily [--dry-run] [--open]  # ingest, lock-or-pass calls (logged), recap cards, daily report page
uv run fh run daily --ai                  # the same, then Claude writes each report's words (ADR 0052). PAID, and doesn't ask: Adam runs it, never Claude Code (docs/runbooks/ai-reports.md)
uv run fh run daily --picks               # Claude's own add of the day (ADR 0067). PAID, and doesn't ask: only Adam runs it. Off in the cloud (FH_DAILY_PICKS)
uv run fh brain chat [--league ID]        # talk with Carter in the Terminal (ADR 0071). PAID; asks once first. Only Adam runs it
uv run fh run weekly [--open]             # ingest, weekly overview per league (FactSheets, calls)
uv run fh push test                       # a test notification to the owner's devices (the cloud runs it: docs/runbooks/phone-app.md Part 3)
uv run fh brain check [--effort low|medium]  # ONE real, paid Claude call on made-up data, traced (a failed first try may be retried once, so at most two) (you run it in your own Terminal; shows the worst-case cost and asks first; never from Claude Code)
uv run fh backup run|verify|restore    # copy what can't be rebuilt to the locked backup bucket (the cloud runs it at 09:17); check one; load one into an EMPTY scratch database
scripts/backup-drill.sh                   # restore the newest real backup into a throwaway local Postgres and compare every table (docs/runbooks/backups.md)
uv run fh fixtures record                 # re-record redacted fixtures (then update contract test counts); --news or --injuries records only that public ESPN feed, no login
scripts/snapshot-schedule.sh status       # snapshot schedule state and logs
scripts/fh-prod.sh league add ...         # ONE fh command against prod (league|report|doctor only); secrets never touch disk
scripts/fh-sql.sh "select ..."            # look at prod through the read-only login (docs/runbooks/read-only-access.md)
scripts/readonly-setup.sh                 # create or refresh that login (once, and after a migration adds a table)
scripts/api-smoke.sh https://<api>        # signs in through Supabase and checks every API route; prints statuses and counts only
scripts/gcp-setup.sh infra|schedule|warm|show  # Google Cloud: accounts, secrets, jobs, schedules, keeping the API awake (docs/runbooks/scheduled-jobs.md)
scripts/vapid-setup.sh [--rotate]         # make the Web Push key pair straight into Secret Manager (docs/runbooks/phone-app.md Part 3)
scripts/healthchecks-setup.sh             # set the Healthchecks schedules from scripts/jobs.conf (always Eastern)
```

## Done means

For any task that changes this repo, keep going until all four are true:

1. The `verify` skill passes, or the PR says what couldn't be checked, or was already failing, and why. Never call that part verified.
2. A PR is open with the evidence: what was checked, what was seen, and what wasn't checked.
3. `/code-review medium` has run on it and its findings are fixed. If a fix changed anything, run `verify` again and update the evidence.
4. The PR ends with a short list of what only Adam can do (merging, paid calls, prod commands), with the exact step for each.

Don't stop to ask before then, unless the request is unclear, or the next step is a key architecture decision, costs money or can't be undone. Big work still starts from a plan Adam approved, and "Rules that are never broken" still apply.

## Keep sessions cheap

Every turn re-sends everything already in the conversation, so what a session loads at the start is paid for on every message. Adam's usage limit was running out early (2026-11-23).

- **Read by need, not by habit.** Start from "Where to look" below. Open `docs/reference/*` only when you're about to touch what they describe, and one ADR, never the folder.
- **Big files in pieces.** `grep -n '^#' <file>` for the headings, then Read with `offset` and `limit`. Search before reading a whole file.
- **Keep command output short.** Pipe `uv run pytest`, `mypy` and `ruff` through `tail -30` (or use `-q`) unless you're debugging a failure, then read the part that failed. Same for `git log` (`-10`) and `gh` or `gcloud` listings (`--limit`).
- **One task per session.** Start a new session when the task changes, and give it a short brief (the files and the finish line), not this conversation.
- **Keep this file small.** It loads in every session. Facts about the code go in `docs/reference/`, decisions in ADRs, lasting principles in `PRODUCT.md`, `DESIGN.md` or `SECURITY.md`, a milestone's state in `docs/roadmap.md`, and step-by-step status in that milestone's plan. There is no session handoff to update: what a session did is in its PR.

## Where to look

| If you are… | Read |
|---|---|
| Changing code, the cloud setup or the database, and need the map | `docs/reference/as-built.md` |
| Working on lock-in calls, lineups or slots | `docs/reference/lock-in-rules.md` |
| Touching `adapters/`, ingest or raw snapshots | `docs/reference/data-sources.md` |
| Running tests, a local database, fixtures or migrations, working on Adam's Mac, or stuck on something odd | `docs/reference/engineering-notes.md` |
| Working on M4 | `docs/m4-plan.md` |
| Planning milestones, the chat buddy or report directions | `docs/roadmap.md` |
| Asking how something is designed, or why | `docs/architecture.md` by section, or the one ADR |
| Rolling out or operating something | `docs/runbooks/` (Claude's part of the report: `ai-reports.md`) |
| Looking for an old finding, plan or status | `docs/archive/` (search it, don't read it whole) |
| Explaining the project without jargon | `docs/plain-english-guide.md` |

## Working with Adam

- **Plans first for anything big or outward-facing.** Adam approves the plan, and separately every background job that gets installed. Commits, pushes and PRs need no approval. A go-ahead covers every step to a finished PR and nothing past it.
- **One branch and PR per deliverable.** Parallel sessions are fine once a plan is approved; check the open PRs and `git worktree list` for overlap first.
- **Write plainly and briefly.** Give steps one by one for anything done by hand, with commands in their own `bash` blocks. Answer "what is X?" directly.
- **Say what was verified and what wasn't,** and call a false alarm a false alarm.
- **Code review findings go on the PR** as inline comments. Fix them all, reply to each with the fixing commit, and resolve the threads.
- **Never tell Adam to `git checkout` a branch that a worktree holds;** it fails. Run `git worktree list` first, and give `git fetch && git checkout --detach origin/<branch>`, or steps with no checkout at all.

## Rules that are never broken

1. **Code computes every number; models never produce a stat.** The engine computes values and candidate moves. Models read FactSheets and MCP tools, and guardrails reject drafts with ungrounded numbers (ADR 0004).
2. **Every recommendation goes through the registry, before tip-off, and is never edited** (ADR 0005). Grades go in a separate table.
3. **Every model call is traced in LangSmith.**
4. **Record real API responses once and test against them** before wiring a new source into the pipeline. Fixtures come only from the redacting recorder (ADR 0012).
5. **Secrets live in environment variables and never in git.** User and league data, including league IDs and ESPN cookies, live in the database, and credentials are encrypted (ADR 0007).
6. **Keep the Claude API key out of the shell used to run Claude Code.** The app reads `FH_ANTHROPIC_API_KEY` from `.env` and never `ANTHROPIC_API_KEY`.
7. **One ADR per architecture choice** in `docs/decisions/`: what, why, what was rejected.
8. **Daily snapshots are never skipped or rewritten.** A missed day can't be recovered (ADR 0014).
9. **One box score per player and game, for every league** (ADR 0022). Leagues differ only in their rules, read from each league's own settings. Never assume scoring from a platform, and never score from platform-reported points (those are only checks).
10. **Never run `fh brain check`, or any other paid call** (`fh brain chat`, `fh brain draft`, `fh brain preview`, `fh run daily --ai` or `--picks`, `fh fixtures record --draft`, or a message in the app from an `fh serve` with `FH_CHAT` on). Only Adam runs those.
11. **Never read `.env` files or print a secret.**
12. **Never run `scripts/fh-prod.sh` or read prod secrets.** Give Adam the command to run. The one exception is `scripts/fh-sql.sh`, the read-only login, and only when Adam says yes ([SECURITY.md](SECURITY.md)).
13. **Never merge a PR.** Adam merges.

## Architecture contracts (enforced by `lint-imports`)

- Layers, top to bottom: `cli` → `api | mcp_server` → `pipeline` → `evaluation` → `brain | reports | delivery` → `facts | registry` → `engine | identity` → `storage | adapters` → `observability` → `config` → `domain`. A module imports only from layers below it.
- `engine` is pure: no `storage`, `adapters`, `identity`, `observability`, `sqlalchemy` or `httpx`.
- `brain` sees only FactSheets and MCP tools: no `storage`, `adapters`, `identity`, `sqlalchemy` or `httpx`.
- A new top-level package must be added to the contracts in `pyproject.toml`.

## Conventions

- **Time:** every datetime is timezone-aware UTC (`domain._base.UtcDatetime`; Ruff's DTZ rules ban naive datetimes). Convert to the user's zone only for display.
- **Domain models** subclass `DomainModel`: frozen, unknown fields rejected. Invariants live in validators (for example, the tip-off guard on `Recommendation`).
- **New tables** enable row-level security in their migration (`ALTER TABLE ... ENABLE ROW LEVEL SECURITY`, no policies). `tests/integration` fails otherwise. Season-scoped tables carry a season (directly or through their league), so a season can be archived to R2 and removed (ADR 0021). Store stats as typed columns, not JSONB.
- **Hot reads** (agents, MCP tools, the API) come from pre-computed read models (`fact_sheets`, `league_player_values`) with one indexed query per tool call. History tables are for batch jobs (ADR 0020).
- **Migrations** are numbered by hand (`--rev-id 0002`). CI runs `alembic check`, so models and migrations can't drift.
- **Structured LLM output** always uses `method="json_schema"`, never forced tool calls (ADR 0015).
- **Logging** uses `observability.logs.get_logger`, never `print`. Keys that name a secret are redacted automatically.
- **Run events** (ops notifications to the phone) go through `observability.events.RunEvents`: started → steps → succeeded | warned | failed ([docs/runbooks/run-events.md](docs/runbooks/run-events.md)). They're about runs only, never secrets or league data. Anything the user acts on is product push from the phone app.
- **Tests** never read the real `.env` (an autouse fixture isolates them). DB tests only run against a database whose name contains `test`.
- **Dates in docs** are absolute (2026-11-02), never relative.
- **Adapters** return platform records keyed by the platform's own player IDs (`domain.records`); only ingest resolves them to canonical players through `identity`.
- **Player identity** is matched by name and team (ADR 0018). When ingest reports an unlinked rostered player, add a link to `identity/overrides.py`.
