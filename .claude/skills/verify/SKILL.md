---
name: verify
description: Prove a change works before calling it done or opening a PR. Picks checks from what changed (Python, migrations, reports, web), runs them, and looks at the rendered report or clicks through the app on made-up data. Use after any code change in this repo.
---

# Verify a change

Passing tests aren't enough for anything a person looks at. Look at it too.

**Never:** prod, `scripts/fh-prod.sh`, any `.env` file, a real password, or `fh brain check`. Everything here runs on made-up data on this machine.

## 1. See what changed

```bash
git fetch -q origin main; git diff --stat $(git merge-base HEAD origin/main); git status --short
```

| Changed | Do |
|---|---|
| Python (`src/`, `tests/`, `scripts/`, `pyproject.toml`, `uv.lock`) | Python checks |
| A table or anything in `storage/` | Python checks, including the migration ones |
| `reports/`, or anything that feeds a card | Python checks + look at the report + click through the app |
| `api/` | Python checks + API types + web checks + click through the app |
| `web/` | Web checks + click through the app |
| Only docs | `ruff check` and `ruff format --check` (they read Markdown code blocks). Nothing else |

Say which rows apply. When unsure, include the row.

## 2. Set up

`uv` may be in `~/.local/bin`. Run `uv sync --locked`, and `npm ci` in `web/` if a web row applies.

Python and app checks need a test Postgres. If `FH_TEST_DATABASE_URL` is already set to a local database, use it. If not:

```bash
.claude/skills/verify/test-db.sh start   # prints the URL. Port taken? add another: start 54330
export FH_TEST_DATABASE_URL=postgresql://fh@localhost:54329/fh_test
```

Shell variables may not carry over between commands, so set them on each one.

If Postgres isn't installed, `test-db.sh` says so. In a cloud session install it with `apt-get install -y postgresql`. On Adam's Mac, ask first.

## 3. Python checks

The same as `.github/workflows/ci.yml`. Run the tests last, on their own, because they use every core (about 2 minutes):

```bash
uv run ruff check . | tail -30; uv run ruff format --check . | tail -5
uv run mypy | tail -30; uv run lint-imports | tail -10
uv run pytest -q -n auto 2>&1 | tail -30
```

- **Skipped `db` tests are not a pass.** They skip silently when `FH_TEST_DATABASE_URL` is missing.
- Never run two test runs on one database: they drop its tables. (The workers of one `-n` run are fine: each makes its own.)

Then, after the tests finish, the migrations:

```bash
DATABASE_URL=$FH_TEST_DATABASE_URL uv run alembic upgrade head
DATABASE_URL=$FH_TEST_DATABASE_URL uv run alembic check
```

**Always write `DATABASE_URL=` on an alembic command, and check the value isn't empty.** Without it, alembic reads `.env`, which can point at the real database.

## 4. Look at the report

```bash
PYTHONPATH=. uv run python .claude/skills/verify/demo.py report <scratch folder>
```

This writes `daily.html`, `weekly.html` and `held.html` (a league whose calls are on hold) from the real report code. Open or screenshot them all and read every card: names, numbers, days, wording, layout. Check that the numbers agree with each other, because the tests don't cover them all: a card that says to lock a player and "ahead in 0% of simulated weeks" is a bug. Without browser tools, headless Chrome works: `--headless --screenshot=out.png --window-size=700,1200 file:///...`.

Two oddities are the samples', not bugs: days inside the cards are in November 2026, and the weekly chart ends at 152 while its text projects 1050.

If the change is to a card these samples don't have, add it to `build()` in `demo.py`. Otherwise you haven't seen it.

## 5. Web checks

The same as `.github/workflows/web.yml`. **Use Node 24** (`web/.node-version`). On another version the tests can crash before they start. If `node -v` differs, put `npx -y -p node@24` in front, such as `npx -y -p node@24 npm test`.

If `api/` changed, first run `uv run fh openapi > web/openapi.json`. Then, in `web/`:

```bash
npm run gen:api && git diff --exit-code -- src/api/schema.d.ts   # a diff here must be committed
npm run typecheck && npm run lint
npm test
npm run build && WRANGLER_SEND_METRICS=false npx wrangler deploy --dry-run
```

After `gen:api`, the rest can run at the same time.

## 6. Click through the app

First the check that does it by itself, in under a minute. It builds the app, starts the made-up data API, opens every league and every **More** tab in a phone-sized browser, and fails on an empty photo circle, a player who played without a usual range bar, or a page error:

```bash
cd web && npm run e2e
```

It needs `FH_TEST_DATABASE_URL` and starts and stops both servers itself, so stop your own first. CI runs it in Safari's engine too (`E2E_SAFARI=1`, after `npx playwright install webkit`). It also fails when the app takes 2 seconds or more to open (`web/e2e/open-time.spec.ts`): find what made it slow, never raise the limit. When you change what a screen draws, add what must always be there to `web/e2e/display.spec.ts`, and a made-up player who needs it to the demo data. Then look for yourself:

Start both in the background. The ports are fixed, because the API only accepts the app from 5183:

```bash
PYTHONPATH=. uv run python .claude/skills/verify/demo.py serve
```
```bash
cd web && VITE_API_URL=http://localhost:8010 VITE_SUPABASE_URL=http://localhost:8010 VITE_SUPABASE_PUBLISHABLE_KEY=demo npm run dev -- --port 5183 --strictPort
```

This is the real API on its own fresh `_demo` database, with a pretend sign-in service. The three `VITE_` values override `web/.env.local`, so don't leave any out.

Open `http://localhost:5183` in whichever browser tool you have:

1. Sign in as `demo@example.com` with any made-up password.
2. The **league menu** at the top holds three made-up points leagues, a busy one, a quiet one and one whose calls are on hold (`demo_points.py`), and a lock-in and a categories league (`demo_formats.py`). "Demo League" is a lock-in screen built by the real code on November numbers, so its calls are past their deadline and show no suggestion. Look at each one, in dark and light mode.
3. Open a move, the yellow line, a lock card, a category, and each tab under **More**.
4. In the lock-in league, tap a lock, reload, check it's still locked, and undo it. Tap one for the opponent.
5. Whatever you changed, at phone width (375) too.
6. Tap **Carter** and send a message. The answer comes from a pretend Carter (`demo_chat.py`), so it's free; one with "broken" in it finds no answer that holds up.
7. Check the console for errors, then sign out.

No browser tool? Say the app wasn't clicked through. Don't call it verified.

After changing Python, restart `serve` (it doesn't reload) and sign in again. The 401s in the console from the old sign-in are expected.

## 7. Clean up and report

Stop the servers you started. If you started the database: `.claude/skills/verify/test-db.sh stop` (same port). `git status` should show only your change.

Then tell Adam, briefly:

- **Checked:** each check and its result, with test counts.
- **Seen:** what you looked at or clicked, and what it showed.
- **Not checked:** anything skipped, and why.

If something fails, fix it and rerun that check. If the failure was there before your change, say so and don't fix it here.
