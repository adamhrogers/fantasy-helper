# Fantasy Helper — Proposed Repository Structure

**Status:** Draft v0.2, revised after Adam's review · companion to [architecture.md](architecture.md)

**Where the repo differs from this proposal (2026-11-15):** the `Dockerfile` is at the root, not under `infra/`, and there is no `infra/` folder: the Cloud Run jobs are defined in `.github/workflows/deploy.yml`, and the cloud setup is `scripts/gcp-setup.sh` with `scripts/jobs.conf`. There are no `daily.yml` or `weekly.yml` cron workflows: timed work runs as Cloud Run jobs in a chain (ADRs 0025, 0028). For what exists file by file, see [reference/as-built.md](reference/as-built.md).

This is a monorepo with one Python package (`src/fantasy_helper/`) whose internal boundaries are linted, plus one PWA (`web/`). Every top-level package exists from M0 with only a docstring, so the import contracts cover every layer. Files and folders marked *(Mx)* inside them are created when that milestone starts, not before.

```
fantasy-helper/
├── README.md                         # what it is, how to run, the architecture diagram
├── CLAUDE.md                         # spec's working rules for AI-assisted sessions
├── PRODUCT.md                        # what the product is for, and what decides what goes in it
├── DESIGN.md                         # how the app and the reports look and read
├── SECURITY.md                       # what is protected, and the rules that protect it
├── REVIEW.md                         # what a code review looks for, and what it leaves out
├── pyproject.toml                    # uv project; ruff, mypy, pytest, import-linter config
├── uv.lock
├── .python-version                   # 3.12
├── .env.example                      # SYSTEM secrets by name only: FH_ANTHROPIC_API_KEY, LANGSMITH_*,
│                                     #   DATABASE_URL, FH_ENCRYPTION_KEY, FH_VAPID_PRIVATE_KEY, NTFY_TOPIC
│                                     #   (never league IDs or cookies: those live in the database)
├── .gitignore                        # .env, data/, node_modules/
├── .pre-commit-config.yaml           # ruff, import contracts, gitleaks
├── alembic.ini                       # migrations config (URL comes from DATABASE_URL)
│
├── .github/workflows/
│   ├── ci.yml                        # lint · types · tests (Postgres service container) · import contracts · secret scan
│   ├── container.yml                 # the image builds, starts and migrates an empty database
│   ├── deploy.yml                    # builds the image, deploys the Cloud Run jobs from main, migrating in between
│   ├── snapshot.yml                  # a manual fallback for the snapshot (no schedule since 2026-11-16)
│   ├── dependabot-auto-merge.yml     # Dependabot PRs merge once CI passes (ADR 0024)
│   ├── web.yml                       # the phone app (web/): install · API types match openapi.json · typecheck · lint · tests · build · Worker dry run (PRs only, not required)
│   └── evals.yml              (M6)   # regression replay when brain/ or prompts/ change
│
├── src/fantasy_helper/
│   ├── config/                       # pydantic-settings (system secrets only); role→model map; feature flags
│   ├── domain/                       # Pydantic models only. ZERO I/O. Imports nothing internal.
│   │   ├── users.py                  #   User, PlatformCredential (ciphertext only), EspnCredentials (in memory)
│   │   ├── league.py                 #   League, LeagueSettings, ScoringRules, RosterSlots, AcquisitionLimits
│   │   ├── player.py                 #   Player, PlayerRef, ExternalId
│   │   ├── stats.py                  #   StatLine, GameLog
│   │   ├── projections.py            #   ProjectionSnapshot, ProjectionRow, InjuryStatus
│   │   ├── takes.py                  #   WatchlistEntry, Take (direction, horizon, conviction)
│   │   ├── trades.py                 #   Trade, TradeSide
│   │   ├── recommendations.py        #   Recommendation, Claim, CallType, Grade, MissCause
│   │   ├── evaluations.py            #   EvaluationPoint (one point on a timeline graph)
│   │   ├── reports.py                #   ReportDocument, Card (the contract the PWA renders)
│   │   ├── push.py                   #   PushDevice, PushMessage (counts and a path, under 4 KB), the push-service allow-list
│   │   ├── runs.py                   #   RunRecord
│   │   └── ports.py                  #   Protocols: LeaguePlatform, ProjectionSource, NewsSource, StatsSource, Notifier, Clock
│   │
│   ├── adapters/
│   │   ├── _http.py                  # shared client: retries, backoff, rate limits, raw capture hook
│   │   ├── redaction.py              # pseudonymize leaguemates + verify nothing identifying remains
│   │   ├── espn/                     # public.py (no login) · league.py (cookies) · mapper.py (ADR 0016)
│   │   ├── sleeper/                  # public.py · league.py · mapper.py
│   │   ├── news/              (M4)   # injury / role-change feeds
│   │   └── yahoo/             (off)  # OAuth adapter, offseason
│   │
│   ├── identity/                     # names.py · matching.py (pure) · crosswalk.py · overrides.py (ADR 0018)
│   │
│   ├── storage/
│   │   ├── db.py                     # engine/session factory (Supabase Postgres)
│   │   ├── crypto.py                 # AES-GCM encrypt/decrypt for platform credentials
│   │   ├── tables.py                 # SQLAlchemy 2.0 typed tables
│   │   ├── repositories/             # users · leagues · credentials · players · league_data · nba · runs
│   │   ├── raw_store.py              # immutable gzipped payloads (disk → R2 at M3)
│   │   └── migrations/               # Alembic
│   │
│   ├── engine/                       # PURE, deterministic. No storage/adapters/brain imports.
│   │   ├── scoring.py                # per-stat projection × league weights
│   │   ├── valuation.py              # replacement level; league-relative z-scores
│   │   ├── schedule.py               # games/week; startable games under lineup rules
│   │   ├── distributions.py          # per-game mean/variance in league scoring
│   │   ├── streaming.py              # add/drop/day plan within acquisition limits
│   │   ├── win_probability.py
│   │   ├── trajectory.py      (M6)   # realized-so-far + projected-remaining for a take/call/trade on a date
│   │   ├── lock_in.py         (M2)   # Sleeper optimal stopping (v2 in M5)
│   │   ├── signals.py         (M5)   # belief signals
│   │   └── baselines.py              # baseline call per call type
│   │
│   ├── facts/                        # FactSheet builder: the ONLY thing models read by default
│   │
│   ├── brain/                 (M4)   # No storage/adapters imports (enforced).
│   │   ├── llm.py                    # gateway: role→model, caching, cost capture, executor interface
│   │   ├── schemas.py                # ReportDraft, CallDraft, Debate (structured outputs)
│   │   ├── guardrails.py             # schema · numeric grounding · candidate-set checks
│   │   ├── graphs/                   # baseline.py (M4) · council.py (M8)
│   │   ├── agents/            (M8)   # analyst · scout · voice · skeptic · editor
│   │   └── prompts/                  # versioned prompt files + manifest (hash → prompt_version)
│   │
│   ├── mcp_server/            (M4)   # FastMCP; few batched read-only tools, in-process for our agents (ADR 0020)
│   ├── registry/              (M2)   # append-only call log · tip-off guard (M2) · follow detection (M4)
│   │
│   ├── evaluation/            (M6)
│   │   ├── grader.py                 # closes windows, computes outcomes
│   │   ├── trajectories.py           # nightly: append evaluation_points; rebuild/backfill from snapshots
│   │   ├── metrics.py                # lift, Brier, calibration, MAE, bootstrap CI
│   │   ├── report_card.py            # grade scale, min-sample rule, best/worst calls
│   │   ├── miss_causes.py            # rules → LLM-judge suggestion → human confirm
│   │   ├── slicing.py                # platform × format × call type × confidence × user × setup
│   │   └── replay.py                 # regression + shadow runs over stored FactSheets
│   │
│   ├── reports/                      # ReportDocument builders: weekly (M2) · daily (M2 engine-only, M4 brain) · scorecard (M6)
│   ├── delivery/              (M3)   # publish · web push
│   │   └── push.py                   # PushSender protocol, the pywebpush sender, VAPID key checks, the messages (ADR 0030)
│   │
│   ├── pipeline/
│   │   ├── snapshot.py               # (M1) daily raw snapshots of public data (ADR 0017)
│   │   ├── ingest.py                 # (M1) snapshots + fresh league data → database
│   │   ├── onboarding.py             # (M1) fh league add
│   │   ├── fixtures.py               # (M1) fh fixtures record
│   │   ├── weekly.py                 # (M2)
│   │   ├── daily.py           (M2)   # engine-only until M4 adds the brain
│   │   ├── grade.py           (M6)   # grade + evaluate (trajectory points)
│   │   ├── notify.py                 # "your report is ready": after commit, once per user and date; the daily report only; never fails a run (ADRs 0030, 0056)
│   │   ├── preflight.py              # data checks that stop the run (fail closed)
│   │   └── runlog.py                 # one record per run
│   │
│   ├── observability/                # logs (redacting) · tracing (LangSmith) · alerts (ntfy) · cost accounting
│   ├── api/                   (M3)   # FastAPI backend-for-frontend
│   │   ├── app.py                    # /livez · /v1/me · /v1/reports · /v1/push (ADR 0029); more routes come with M5
│   │   ├── auth.py                   # Supabase JWT verification against its public keys; user id on every request
│   │   └── schemas.py                # the API's request and response models (web/openapi.json is generated from them)
│   └── cli/                          # Typer: `fh version | keygen | doctor` (M0); `league add | ingest | run | push test | grade | fixtures record | mcp serve | replay` later
│
├── web/                       (M3)   # PWA: Vite + React + TypeScript (built 2026-11-16; docs/runbooks/phone-app.md, part 2)
│   ├── package.json                  # exact pins; `packageManager` pins npm 11 (Cloudflare's npm 10 can't install vitest)
│   ├── .node-version                 # Node 24, for CI and Cloudflare
│   ├── wrangler.jsonc                # an assets-only Cloudflare Worker named `fantasy-helper` (SPA fallback)
│   ├── vite.config.ts                # vite-plugin-pwa in injectManifest mode; the build id comes from build-id.ts
│   ├── openapi.json                  # the API's committed schema (`fh openapi`); `npm run gen:api` makes src/api/schema.d.ts from it
│   ├── build-id.ts                   # the footer's build code: a hash of the app's sources, not the commit
│   ├── .env.example                  # VITE_API_URL · VITE_SUPABASE_URL · VITE_SUPABASE_PUBLISHABLE_KEY · VITE_SIGN_IN_WITH_CODE
│   ├── headers.template              # the _headers file's template; the build fills in the API's and Supabase's exact addresses (headers.ts)
│   ├── public/                       # icons · favicon; scripts/make_icons.py draws them
│   └── src/
│       ├── main.tsx · App.tsx        # sign-in, then the league screens; the update bar
│       ├── config.ts                 # the three build variables, checked
│       ├── api/                      # client.ts (token in a header, never cached) · schema.d.ts (generated) · types.ts
│       ├── auth/                     # Supabase sign-in: password, and the emailed code behind VITE_SIGN_IN_WITH_CODE
│       ├── lib/                      # freshness.ts (today in the user's zone) · install.ts (iOS install help)
│       ├── components/               # CardView (an unknown kind is a plain card) · ReportCards (a report as cards, when it has no screen) · SignIn · banners
│       ├── look/                     # Home (menu, theme, warnings) · each league type's screen · More
│       ├── sw.ts                     # the service worker: app shell, and a notification for every push (nothing signed-in cached)
│       ├── notification.ts           # what a push shows, and the one path a tap opens (shared by the worker and the page)
│       ├── push.ts · usePush.ts      # turning notifications on and off for this phone; the permission request comes first in the tap
│       ├── useNotificationOpens.ts   # a tap while the app is open: refresh
│       └── features/ · charts/       # (later) watchlist · scorecard · onboarding · chat · timeline graphs (M6)
│
├── tests/
│   ├── conftest.py
│   ├── fixtures/recorded/            # REDACTED real responses: espn/<league>/…, sleeper/<league>/…
│   ├── unit/                         # engine, facts, guardrails, identity, crypto
│   ├── contract/                     # each adapter vs recorded responses
│   ├── golden/                       # hand-calculated scoring cases (M2 exit criterion, forever)
│   └── integration/                  # full pipeline on fixtures + Postgres
│
├── evals/
│   ├── setups/                       # baseline.yaml · council-v1.yaml (graph + role→model + prompt versions)
│   └── datasets/              (M6)   # LangSmith dataset exports of graded days
│
├── scripts/                          # cloud setup and ops: gcp-setup.sh · gcp-secrets.sh · jobs.conf · fh-prod.sh ·
│                                     #   healthchecks-setup.sh · snapshot-schedule.sh · api-smoke.sh · vapid-setup.sh (the push keys)
├── Dockerfile                        # one image: every Cloud Run job, and the API from M3 part 3
│
└── docs/
    ├── architecture.md
    ├── repo-structure.md
    ├── roadmap.md
    ├── decisions/                    # ADRs: 0001-python-langgraph-langsmith.md, 0002-one-mcp-server.md, …
    ├── spikes/                (M1)   # per-stat projections, game logs, news, lock visibility, injury timing
    ├── runbooks/                     # ESPN cookie refresh · failed run · late report · onboarding a friend
    └── case-study/                   # weekly metric snapshots · before/after reports · trace screenshots
```

## Conventions

- **Naming:** the package is `fantasy_helper` and the CLI is `fh`. Modules are nouns and functions are verbs.
- **Configuration:** system secrets live in environment variables. User, league and credential data live in the database. Nothing sensitive ever lives in the repo (architecture §12.1).
- **Local runtime data:** `data/` (gitignored) holds the raw payload store until it moves to R2 at M3.
- **Fixtures:** only recorded through `fh fixtures record`, which always redacts before writing. Hand-edited fixtures aren't allowed.
- **Prompts:** plain files in `brain/prompts/`. The manifest hashes each one into a `prompt_version` that is stored on every call.
- **ADRs:** one per architecture choice, numbered and never deleted. A reversed decision gets a new ADR that supersedes the old one.
- **Import contracts** (in `pyproject.toml`): `domain` is a leaf. `engine` doesn't import `storage`, `adapters` or `brain`. `brain` doesn't import `storage` or `adapters`. Interfaces (`api`, `cli`, `mcp_server`) are imported by nothing.
