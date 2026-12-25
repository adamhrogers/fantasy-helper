---
name: checkup
description: Health check of the fantasy helper app against its number targets (on-time reports, Claude's rejected drafts, AI cost, CI time, what broke). Use for "checkup", "how is the app doing" or "is the app healthy".
---

# Checkup

How the app is doing, not what's waiting on Adam (that's `what-needs-me`). Run it only when asked. Read only: never change, post, rerun or schedule anything. Code computes every number here: report what the queries and commands return, and don't add your own arithmetic.

## 1. GitHub (works anywhere)

Is anything broken on `main`? The latest run of each workflow:

```bash
gh api "repos/adamhrogers/fantasy-helper/actions/runs?branch=main&event=push&per_page=50" --jq '.workflow_runs | group_by(.name)[] | max_by(.created_at) | [.name, .status, .conclusion, .created_at, .html_url] | @tsv'
```

CI time, in seconds, over the last 20 full runs (runs under 90 seconds skipped the tests):

```bash
gh api "repos/adamhrogers/fantasy-helper/actions/workflows/ci.yml/runs?status=success&per_page=100" --jq '[.workflow_runs[] | select(.run_attempt == 1) | (.updated_at | fromdateiso8601) - (.run_started_at | fromdateiso8601) | select(. >= 90)][0:20] | sort | {runs: length, median_s: .[length / 2 | floor], p90_s: .[(length * 0.9 | ceil) - 1]}'
```

## 2. Production (Adam's Mac, with their yes)

This needs `gcloud` signed in, so it works in Claude Code on Adam's Mac and not in a cloud thread. Without it, mark these rows "not checked" and say to ask for a checkup on the Mac.

**Ask before the first query**, once, naming the four. Go ahead only on a yes in this conversation ("checkup, prod ok" counts). `scripts/fh-sql.sh`, the read-only login, is the only way to prod here. Never run `scripts/fh-prod.sh`.

From a current checkout:

```bash
for q in morning_reports claude_drafts ai_cost recent_runs; do echo "== $q"; scripts/fh-sql.sh --wide "$(cat .claude/skills/checkup/$q.sql)"; done
```

## 3. Grades (Adam runs it)

Give Adam this, and read what they paste back. Don't hold up the rest of the answer for it.

```bash
scripts/fh-prod.sh report grades
```

If Claude's drafts are at a "Act" line below, also give them `scripts/fh-prod.sh report rewrites`, which shows why.

## Targets

| Number | OK | Act | From |
|---|---|---|---|
| Morning report pushed by 8 a.m. | No missed day in 30 | 2 or more missed | `morning_reports` |
| Lock and streaming calls beat the simple choice (average lift when choices differ) | Above 0 and not "Incomplete"; better, the whole 95% range above 0 | 0 or below once not "Incomplete" | grades |
| Matchup odds error (Brier score, lower is better) | Under 0.25, and best under 0.20 | 0.25 or more once not "Incomplete" | grades |
| Claude's drafts, of the newest 21 reports | At most 7 rewritten and 1 fallback | 11 rewritten or 3 fallbacks | `claude_drafts` |
| AI cost | Under $3 a month | Over $5 a month | `ai_cost`, the month's total and pace |
| CI time | p90 under 210 seconds | p90 over 300 seconds | GitHub |

A number between OK and Act is "Watch". "Incomplete" grades and fewer than 21 drafts are "Too early": show the number and the count.

## Answer

Short enough to read on a phone.

1. One line first: the worst thing found, or that nothing needs action.
2. A table: number, value now, status (OK, Watch, Act, Too early, Not checked).
3. **Broke since yesterday:** failed workflows from step 1, and the rows `recent_runs` lists, in plain words. "degraded" means the run finished with a warning or with one league missing. Say "nothing" only if both were checked.
4. For each "Act", one next step.

Keep league and player names out of anything written to the repo.
