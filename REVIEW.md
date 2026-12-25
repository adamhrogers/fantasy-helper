# Review instructions

Adam relies on this review before he merges: security first, then logic errors. `CLAUDE.md` has the project's rules. For a change to `web/` or a report's words, also read `DESIGN.md`; for sign-in, the API, secrets or permissions, `SECURITY.md`. This file says what to look for, and what to leave out.

## Only report what's real and matters

- Report a finding only if you can name the input or state that sets it off and what goes wrong. If it can't happen, leave it out.
- Read the code before you claim how it behaves, and cite the `file:line` that shows it. A name, a comment or a doc isn't evidence.
- If you can't confirm something important from the code (how an outside API behaves, say), report it, and say what you couldn't check.
- Finding nothing is a fine result. Never add a finding to fill the list.

## What Important means here

- **Security:** a secret or credential reaching git, a log, a trace, a model or an error message. Personal or league data reaching git, a log an ops alert (ntfy, Healthchecks) or a push notification's text. Outside text (news, team names) reaching a model as instructions instead of marked data. A user reading or changing another user's data. The server sending a request to an address a user supplied without checking it against a fixed list of hosts, as `domain/push.py` does. New access or permissions that the change doesn't need.
- **An outside attacker getting in:** assume they have read this public repo and know the API's address. An API route other than `/livez` that answers without a valid sign-in, or a weaker token check in `api/auth.py`. A way for a stranger to create an account or be linked to someone else's. Input from a request, a league or a news source that ends up run as SQL, a shell command or code in the page. A looser list of allowed sites (CORS) or content-security policy than the change needs. The internet-facing API given the key that decrypts league logins, or any secret it doesn't need. An error or public page that reveals private data or how to get in. A request that lets a stranger exhaust the API, its database connections or an outside service, such as input with no size limit or costly work before the sign-in check.
- **Wrong advice:** a wrong number, player, date or league rule in a report, a call or a grade.
- **Lost or changed history:** a missed or rewritten snapshot, an edited call, or a call saved after tip-off.
- **Silent failure:** a job that fails, or does only part of its work, and reports success or sends no alert.
- **One failure taking down the rest:** one source, league, device or model call that stops the others' reports.
- **Unplanned cost:** a paid model call that can run, repeat or retry beyond its limit.
- **A broken hard rule:** anything that breaks one of the "Rules that are never broken" in `CLAUDE.md`, such as a model call that isn't traced.

Style, naming and refactoring ideas are nits at most.

## Always check

These have gone wrong here before, or nearly did.

- **Player merges:** a new table with a `player_id` is handled in `merge()` in `storage/repositories/players.py`.
- **Dates:** NBA days are Eastern. Look for a user's time zone, UTC or the machine's own date used in their place.
- **Matchups:** a matchup's length and dates come from the league's own data, never from an assumed 7 days or calendar week.
- **Today's games:** a game that has started, finished or been postponed today is counted once, not twice and not zero times.
- **Our totals against the platform's:** when they differ, the report shows both numbers. When they agree, it says nothing.
- **Rules read from live data:** a rule about how ESPN or Sleeper behaves fits all the recorded data, not most of it. If some doesn't fit, the change says so instead of working around it.
- **Thin data:** a player who is injured, new or has few games doesn't lead to a confident call, such as dropping a star.
- **Reruns and retries:** running a job twice, or again after it stopped halfway, doesn't repeat a call, a notification or a charge, and stays within each source's request limits.
- **Outside calls:** each has a timeout, so a slow server can't hold up the morning run.
- **Setup:** a new setting or secret reaches every job and environment that needs it, and a missing one fails loudly.
- **Workflows:** actions are pinned to a full commit SHA, and code from an unreviewed branch never runs where secrets are available. The one exception is the LangSmith key in `ci.yml`'s smoke trace; a second one is a finding.
- **Script output:** a script that checks or records real league data prints structure and counts, never leaguemates' names. Commands that show users their own leagues are fine.
- **Tests:** a fix or a new rule has a test that would fail without it.

## Leave out

- What CI already enforces: Ruff, mypy, import contracts, and migrations that don't match the models.
- `uv.lock`, `web/package-lock.json` and `web/src/api/schema.d.ts`, unless a dependency change is itself the risk.
- The contents of `tests/fixtures/recorded/`, except a secret or personal detail that wasn't redacted, or a file that looks edited by hand instead of re-recorded.
