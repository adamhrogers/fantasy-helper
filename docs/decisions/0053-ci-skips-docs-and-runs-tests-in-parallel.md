# ADR 0053: CI skips the Python checks for docs, and runs the tests in parallel

**Status:** Accepted · 2026-12-24

## Decision
- **A PR that only changes docs skips Postgres, mypy, the import contracts, the tests and the migration check.** `scripts/ci-docs-only.sh` holds the list of what counts: Markdown under `docs/` and `.claude/`, `CLAUDE.md` and `REVIEW.md`. Anything else, or a mix, runs everything.
- **The job still runs, and skips steps inside itself.** Ruff and the secret scan run on every PR.
- **A push to `main` always runs everything.**
- **The tests run with `pytest-xdist`, one worker per core** (`-n auto`). Each worker makes its own database next to `fh_test`. The read-only login's role belongs to the whole server, so its tests carry an `xdist_group` mark, which `--dist=loadgroup` keeps in one worker, and use one database of their own that the next run can find and drop if this one is killed.

## Why
- PR 87 changed two Markdown files and its check took 5 minutes 33 seconds. The tests were 277 of those 333 seconds, run one at a time. mypy was 22, starting Postgres 16, and everything else under 20. Recent PRs with code took about the same. In parallel, the first run on GitHub took 118 seconds for the tests and 169 for the job.
- `main` requires this job by name (ADR 0024). A required check that never starts blocks its PR, so the workflow can't use a `paths` filter.
- On `main` a newer push cancels the run before it. If a docs push could skip, it could cancel a code push's run and leave that code unchecked.
- Ruff checks the code blocks in Markdown files, so a docs PR can break it.
- The list names what is safe, so a new kind of file runs everything until someone adds it. `docs/runbooks/backups.md` isn't safe: a test reads it. A test fails if another doc is read and not excluded. `README.md` isn't safe either: the package is built with it.

## Rejected
- **`paths-ignore` on the workflow:** see above.
- **Skipping the whole job with a job-level `if`:** GitHub counts a skipped job as passed, so a mistake in the step that decides could pass a PR with nothing checked. It also needs a second job to decide.
- **Choosing which Python tests to run from what changed:** the tests cross layers, so a wrong guess hides a break, for a minute saved.
- **Splitting the tests over several jobs:** each job's name would have to be required in the ruleset, and each would pay the setup again.

## Consequences
- Tests must not depend on running alone or in order. Give anything shared outside the worker's own database an `xdist_group`.
- `web.yml`, `container.yml` and `deploy.yml` already run only for the files they check, so they didn't change.
