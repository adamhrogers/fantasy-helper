# Engineering notes: commands, this Mac, database tests, fixtures, gotchas

**Read this when** you run the test suite, need a local database, record fixtures, write a migration, or hit something odd. It was §6 of `session-handoff.md` until 2026-11-23.

**Commands:** `uv sync`, `uv run pytest -n auto`, `uv run ruff check . && uv run ruff format .`, `uv run mypy` (strict), `uv run lint-imports`, `uv run alembic upgrade head`, `uv run fh doctor`. There are 434 tests on `main` at `f7544b2` (404 run without a database; the other 30 need `FH_TEST_DATABASE_URL` and are skipped without it): unit, golden (`tests/golden/`, the hand-checked scores), contract (`tests/contract/`) and integration (DB). In a fresh worktree, `uv` and `gcloud` may not be on the shell's PATH: they live in `~/.local/bin` and `~/google-cloud-sdk/bin`.

**This Mac and Homebrew (2026-11-14).** Adam's laptop is a 2018 Intel MacBook Pro on macOS 14. Homebrew moved Intel Macs to its lowest support tier in 2026 (no new prebuilt packages; support ends 2027-09-01), so **any `brew install` or `brew upgrade` that touches an updated package compiles from source**: a `brew upgrade` spent hours on LLVM and Rust just to update uv. So:
- **Never suggest a plain `brew upgrade`.** Run `brew outdated` and upgrade one package by name, only if it's needed.
- **Big tools come from their own installers:** uv from Astral's installer in `~/.local/bin` (update with `uv self update`), and `gcloud` from Google's installer in `~/google-cloud-sdk` (update with `gcloud components update`). Homebrew keeps only small things (`gh`, `postgresql@17`, `python@3.14`).
- **The laptop's snapshot schedule is gone (2026-11-16).** If it's ever reinstalled (`scripts/snapshot-schedule.sh install`), the plists store uv's absolute path from that moment, so moving uv again means reinstalling the schedule (with the new uv first on PATH) before removing the old one, or the snapshots silently stop.
- The project's Python is the python.org 3.12 framework build, not Homebrew's.

**Database tests locally** need a throwaway Postgres. Homebrew's `postgresql@17` is installed but **isn't a service**:
```bash
PGBIN=/usr/local/opt/postgresql@17/bin; export LC_ALL=en_US.UTF-8; D=<scratch dir>/pg
"$PGBIN/initdb" -D "$D/data" -U fh --auth=trust -E UTF8
"$PGBIN/pg_ctl" -D "$D/data" -o "-p 54329 -c unix_socket_directories='' -c listen_addresses=localhost" -l "$D/server.log" -w start
"$PGBIN/createdb" -h localhost -p 54329 -U fh fh_test
FH_TEST_DATABASE_URL=postgresql://fh@localhost:54329/fh_test uv run pytest -n auto
"$PGBIN/pg_ctl" -D "$D/data" -m fast stop
```
TCP only, because long scratch paths exceed the 103-byte Unix socket limit. `LC_ALL` is required, or the postmaster refuses to start. DB tests refuse any database whose name lacks "test".

**Fixtures:** `uv run fh fixtures record` re-records 22 redacted fixtures to `tests/fixtures/recorded/`. It verifies its own output (no original name, ID, cookie or league ID may remain) and writes nothing otherwise. An independent check found 0 of 148 identifying values. **Contract tests pin exact counts from the 2026-11-06 recording** (155 rostered, 118 transactions, 90 matchups, …), so re-recording means updating those numbers in the same change. Fixture files must stay under 500 KB (pre-commit hook): the recorder empties player stat arrays in roster and matchup files.

**Migrations:** numbered by hand (`--rev-id 0003`), generated with autogenerate against a scratch DB at the previous head. Every new table needs `ALTER TABLE … ENABLE ROW LEVEL SECURITY` (a test enforces it). CI runs `alembic check`.

**Gotchas that already bit us (don't relearn them):**
1. **pydantic-settings with `populate_by_name=True` matches env vars by field name too.** The shell's `ANTHROPIC_API_KEY` filled `anthropic_api_key`. Settings match by **alias only**, plus `env_ignore_empty=True` (`KEY=` means unset). Tests cover both.
2. **httpx drops a URL's own query string whenever `params=` is passed, even `{}`.** `get_raw` passes `params or None`; repeated keys go as lists (`{"view": ["mSettings", "mTeam"]}`).
3. **SQLAlchemy doesn't order inserts by foreign key without `relationship()`.** The crosswalk uses bulk Core inserts: players, then links.
4. **Typer's pretty tracebacks show local variables**, which can hold secrets, so they're disabled.
5. **Redaction false positives:** a 4-letter team abbreviation inside the ESPN field `isAutoReactivate`, and leaguemates' first names matching NBA players. Values under 8 characters only match as whole words; members are tracked by full name and display name.
6. **gitleaks `generic-api-key`** treats an empty `KEY=` followed by a long-token line as a secret. In `.env.example`, empty secret keys sit at the end of their block, followed by a blank line or comment.
7. **zsh doesn't word-split `$VAR`.** Inline `$(git rev-list --all)` instead.
8. **The Supabase direct connection is IPv6-only** and unreachable here and from GitHub Actions. Use the **session pooler** URL. psycopg never prepares statements (`prepare_threshold=None`), so the transaction pooler would work too.
9. **langchain-anthropic defaults `with_structured_output` to forced tool calls**, which current Sonnet/Opus reject. Always pass `method="json_schema"` (ADR 0015).
10. **Ruff S105** flags enum values containing "pass" (lock-or-pass); the code uses targeted `# noqa: S105` with a reason. Curly apostrophes in strings trip RUF001, so write `’`.
11. Scripts that read downloaded or raw data run with `uv run python -I` from a scratch folder, and print structure only.
12. **Supabase Free, checked against its docs on 2026-11-06:**
    - 500 MB database size, a billing quota with Fair Use restrictions when exceeded
    - 2 GB fixed disk, read-only at 95%
    - 500 MB RAM; two active projects
    - pauses after a week idle
    - **no automatic backups**

    The dev project is in `us-east-1`.
13. **Measured latency and size (2026-11-06; ADRs 0020, 0021):**
    - **From the Mac:** about 34 ms per query round trip and about 600 ms per new connection. Hot queries take 0.3–2.7 ms on the server.
    - **One synthetic season:** 720,000 projection rows. At JSONB's real size (about 380 bytes a row) that's about 275 MB; typed columns cut it to 173 bytes a row.
    - **Five seasons:** 2 GB, so past seasons go to Parquet in R2 (about 13 MB a season of projections).
    - **Bloat:** a bulk insert that fails and rolls back leaves dead rows that inflate table size until `VACUUM FULL`. Measure sizes on a clean load.
14. **The web tests need Node 24 (2026-11-23).** `web/.node-version` says 24, and Node 23.5 on the laptop can't start Vitest's jsdom environment. Don't `brew upgrade` for it (it compiles from source here): use a standalone build from nodejs.org, checksum verified against its `SHASUMS256.txt`, kept outside the repo, and put its `bin/` first on `PATH` for the `npm` commands.
