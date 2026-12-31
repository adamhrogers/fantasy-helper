# Claude in the morning report

**Written:** 2026-12-22. **Design:** [ADR 0052](../decisions/0052-the-ai-step-runs-after-the-engines-work-is-committed.md). **Who:** Adam runs every command here in his own Terminal. The ones marked **paid** cost a cent or so each, and never run through Claude Code.

## Try it on the laptop

Build today's facts in the dev database (free; the first run in a while loads days of snapshots in one go, so let it finish):

```bash
uv run fh run daily
```

See what Claude would write for one league (**paid**, asks first; `uv run fh league list` shows the IDs). A rerun with the same facts is free:

```bash
uv run fh brain preview --daily --league LEAGUE_ID
```

The whole morning with Claude on (**paid**, and it does **not** ask first: `--ai` is the yes):

```bash
uv run fh run daily --ai --open
```

What it all cost:

```bash
uv run fh brain costs
```

## How often drafts are rejected

Free and read-only, on the real reports ([ADR 0055](../decisions/0055-rewrite-rates-come-from-the-attempt-log.md)):

```bash
scripts/fh-prod.sh report rewrites
```

It shows how many reports needed a rewrite, how many fell back to the engine's words, and why, by week and league. The daily run also warns once when 11 of the newest 21 reports were rewritten or 3 fell back (and again on Mondays while that lasts), and Monday's notification ends with the past week's line. A league Claude was never called for isn't counted; that morning's warning covers it. The limits are at the top of `evaluation/rewrites.py`. The count restarts when the prompt, model, effort, setup or guardrails change.

## Turn it on in the cloud (once, before the PR merges)

A deploy fails if a secret is empty, so do this first, from the PR's code.

1. In the Claude Console, make a second key **in the workspace that has the $25 monthly limit**, and make a LangSmith key. Save both in Bitwarden.
2. Create the empty secrets and who may read them:

```bash
scripts/gcp-setup.sh infra
```

3. Type each key at its hidden prompt:

```bash
scripts/gcp-secrets.sh fh-anthropic-api-key fh-langsmith-api-key
```

4. Check that both show 1 enabled version:

```bash
scripts/gcp-setup.sh show
```

An EU LangSmith account also needs `LANGSMITH_ENDPOINT` on the daily job, which `deploy.yml` doesn't set.

## Turn it off

This stops Claude's words. The engine's report carries on as before. To stop every paid call, also turn off [Claude's own add](#claudes-own-add-of-the-day), which has its own switch. Takes effect with the deploy:

```bash
gh variable set FH_DAILY_AI --env prod --body false
```

```bash
gh workflow run deploy.yml
```

To turn it back on, set it to `true` and deploy again.

## Claude's own add of the day

A separate switch, **on** in the cloud since Adam approved the cost (2026-12-31): about 3.4 cents a league each morning, so about $3 a month for three leagues (ADR 0067). It shares the $1 limit for each report date with Claude's words. To turn it off:

```bash
gh variable set FH_DAILY_PICKS --env prod --body false
```

```bash
gh workflow run deploy.yml
```

To turn it back on, set it to `true` and deploy again. To try it once on the laptop (PAID, and it doesn't ask): `uv run fh run daily --picks`.

A missing pick leaves the report as it is and warns with `Claude's own add is missing in 1 league:` and the reason. Most reasons are in the table below. Its own is `the answer failed the checks`, with what failed: `unknown_player`, `no_reason`, `no_fact`, `unknown_fact`, `number` (it isn't in the question) or `name` (someone who isn't in it). Nothing to do, unless it repeats.

## Talk with Carter in the Terminal

The chat is in the app but switched off (`FH_CHAT`, ADR 0073), and the cloud isn't set up for it yet. To try Carter on the laptop (ADR 0071), update the dev database and today's facts (free):

```bash
uv run fh migrate
```

```bash
uv run fh run daily
```

Then talk (**paid**: about 5 to 7 cents for a new question and 2 to 4 for a follow-up; it asks once first, and never spends more than 75 cents a day or $15 a month):

```bash
uv run fh brain chat --league LEAGUE_ID
```

Everything typed there, your takes on the players and the league's facts go to Anthropic and LangSmith. An empty line ends it. `uv run fh brain costs` shows what it cost.

## When the words are missing

The report is still the engine's, complete and graded. The run ends with a warning that says why:

| What it says | What it means | What to do |
|---|---|---|
| `the model call ended: no_key`, `bad_key` or `no_tracing` | A key is missing or mistyped, or tracing is off | Type the keys again (above), then deploy |
| `rejected` | Anthropic refused the request: often the monthly limit or a revoked key | Check the Console |
| `refusal`, `truncated`, `invalid_output` | Claude didn't give a usable answer | Nothing, unless it repeats |
| `timeout`, `server_error`, `rate_limited`, `connection_error` | Anthropic was slow or down | Nothing, unless it repeats |
| `still failed the guardrails after the rewrite` | Both drafts broke a rule, such as typing a number | Tell Claude if it repeats: the prompt may need work |
| `over_budget` | The $1 limit for that report date is used up | `fh brain costs` shows on what |
| `out_of_time` | The engine's retries left too little of the job's 30 minutes, or Claude's earlier answers were slow | Nothing, unless it repeats |
| `trace_failed` or `halted` | A trace or a log row wasn't saved, so no more calls were made | Check LangSmith's status |
| `tip-off passed before the picks could be logged` | The run was late, and a pick can't be logged after tip-off | Nothing |
