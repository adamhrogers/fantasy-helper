# M4 lane A: the brain baseline

Written on 2026-11-29, and approved by Adam the same day. No code had been written then. This gives the order of work, not a calendar. "You" means Adam, and "I" means Claude Code.

## Context

Every report today is built by the engine, with no model calls. M4 adds Claude. Lane A builds the parts and lets you try them by hand. Lane B then connects them to the morning run.

The rules stay the same: code computes every number, every recommendation is logged before tip-off and never edited, every model call is traced, and the engine-only report is always saved first. If the AI step fails, you still get that report.

**M4 is done when**, five mornings in a row:
- The report reaches your phone by 8 a.m.
- Every call in it is in the registry. Accepted AI recommendations have a trace ID on their own row.
- Every model attempt, including recaps, retries and failed drafts, has a trace ID in the attempt log. Attempts that don't recommend a move have no registry row, so the log covers them.
- The cost of each report is recorded.

## What you've decided (2026-11-29)

| Topic | Decision |
|---|---|
| Model | Sonnet 5.6 (Sonnet 5.5 until 2026-12-24), medium effort, both configurable. Compare with low effort on the same saved facts. |
| Registry | Engine rows don't change. Each AI-backed recommendation gets its own row. A new log records every attempt. Grading never counts the same move twice. |
| First call | Made-up data first. Real sheets only once the guardrails work, run by hand first. From then on, real sheets may go to Anthropic and LangSmith, including in scheduled reports. |
| Trace failure | Not set up: don't call Claude. A send error or timeout: discard the draft, use the engine-only report, record the cost and warn. Don't poll LangSmith to read the trace back. |
| Reports | Daily only. The weekly report stays engine-only. |
| AI's role | Choose, rank, explain and challenge the engine's optional moves, and set confidence. The engine's lock-or-pass calls always stand and are always shown. |
| Spending | $1 per run in the app, and $25 a month in the Console. Chat (M4b) gets its own budget. |
| Refusal | Use the engine-only report. No fallback model. Record the cost and warn. |

## Also approved with the plan (2026-11-29)

These eight started as my recommendations. You approved them with the plan, with no changes.

1. **Choosing moves safely.** Each gain in today's streaming plan assumes the earlier moves were made (`engine/streaming.py`, `plan_streams`). If the AI skipped or reordered moves, the gains could be **wrong**, even if every number matched the sheet.
   - For daily reports, the engine will score up to six moves individually, plus every allowed combination. Code looks up the gains for the AI's choice.
   - In by-hand previews of weekly sheets, the AI can only keep the first few moves, in the engine's order.
2. **Where the AI has moves to choose from.** The engine only proposes moves in points leagues without lock-in, and only when adds are left. Elsewhere, the AI can only explain and question. Adding engine moves for other formats would be separate work.
3. **Moves in the daily report.** It has none today. B1 adds the engine's moves first, without AI, so the fallback has them too. The weekly report may show a different engine plan that morning, so cards will say "AI pick" or "Engine plan".
4. **Confidence.** The AI picks low, medium or high. Code stores 0.55, 0.70 or 0.85, so the model never makes up a number. These are starting values, not measured odds, so reports show only the words. We'll adjust them once there are grades.
5. **Repeated advice.** AI rows have the report date in their key, so each day's row has its own trace and confidence. Grading counts a move once a week per AI setup, using the first row.
6. **Stricter spending and tracing rules.** The $1 limit also covers all scheduled attempts for the same report date, so reruns can't exceed it. After the first trace failure, or if an attempt can't be saved to the log, the AI makes no more calls in that run.
7. **What by-hand previews save.** The A1 check never saves anything to the database. After A6, previews save only an attempt row, including the draft if it's accepted. They never save a report or recommendation. Each has its own $1 limit and counts toward the $25.
8. **Which mornings count.** A morning counts only if every league due a daily report gets an accepted AI report. Otherwise, five engine-only mornings could pass M4. A fallback still protects the report, but restarts the count.

## How it fits together

```
1. Engine run → save its report and calls → commit, releasing the database lock
2. For each league: saved daily sheet → writer → guardrails → at most one rewrite
      Accepted → log AI rows + replace the report (one short transaction)
      Anything else → keep the engine-only report
3. Build the report page → send the push → record the run and its cost
```

- **Gateway:** all model calls go through `brain/gateway.py`. Only `brain/live.py` creates the model client. Tests replace it through an executor interface, which also leaves room for Batch (ADR 0010).
- **LangChain:** ADRs 0001 and 0015 chose it. Anthropic's own SDK would be more direct but would replace that choice. This plan keeps LangChain, with tests of the exact request it sends.
- **Attempts:** SDK retries are off. The gateway can retry one temporary API error, and the guardrails can ask for one rewrite. Each league gets at most three attempts in total. Read timeouts aren't retried.
- **Time limits:** to start, 180 seconds per attempt, 15 seconds to send a trace and 10 minutes for the AI step. That step must also leave time before the job's 30-minute limit, because engine retries can already wait 7 minutes. No attempt starts unless it can finish in time.
- **Where data lives:** `brain` never touches the database. `pipeline` gives it sheets and saves the results. `ReportDraft` lives in `domain`, because `brain` and `reports` can't import each other.
- **Tool calls:** the nightly report makes none (architecture §5.4).

## Lane A, PR by PR

Sizes: S is small, M is medium and L is large. Every PR needs the project checks to pass before it's committed, pushed or opened. You merge.

| PR | What it adds | What you can see or try | Size | Needs |
|---|---|---|---|---|
| **A1** (merged, PR #56) | Gateway, tracing, cost and spending checks, `fh brain check` | **First real model call**, on made-up data. See the answer, trace ID, tokens and cost. | M | – |
| **A2** (merged, PR #58) | LangGraph `baseline` graph, `ReportDraft` and a redacted recording | A made-up draft, labelled "not checked". You record one response. | M | A1 |
| **A3** (merged, PR #59; real-data preview deferred) | Guardrails, one rewrite and the engine-only fallback | Bad drafts getting caught, at no cost. Then **your first real-data preview**, using a saved weekly sheet from the dev database. | L | A2 |
| **A4** (merged, PR #60) | Prompt manifest and `baseline` setup | The setup and prompt version on each preview. CI fails if a prompt changes without a new version. | S | A2 |
| **A5** (merged, PR #57) | Saved, hashed daily sheets with scored moves and combinations | Sheet sizes and scored moves in the terminal. With A3, real daily previews. | L | – (A3 for previews) |
| **A6** (merged, PR #61) | Attempt log, saved drafts, spending across reruns and AI registry helpers | `fh brain costs` shows the cost of each preview, and later each report. Repeating a preview reuses its draft for free. | L | A3–A5 |
| **A7** (merged, PR #68) | Read-only, in-process MCP server v1 | `fh brain tools` lists the tools and runs one on dev data, with no model call. | M | Saved data only |
| **A8** (merged, PR #69) | `evaluate_move` MCP tool | Score a move by hand and get the engine's answer. | M | A5, A7 |

This follows your order, with two additions. A5 is needed because daily sheets aren't saved today, and A6 has to come before scheduled calls. `evaluate_move` is separate because it runs the engine instead of only reading data.

### Design details for A2–A8

**A2: draft and graph**
- `domain/drafts.py` has a summary and items. Each item has a candidate ID, text, an optional challenge, and low, medium or high confidence. Explanations of locks and recaps refer to existing engine cards and never replace them.
- The schema sent to Claude leaves out unsupported limits, such as lengths, ranges and recursion. Code checks lengths and counts.
- Structured output always uses `method="json_schema"`, never forced tool calls.
- Extend `fh fixtures record` to record one response to the **made-up** sheet. Save only the response body, with IDs and thinking removed, and never the headers. You run it by hand. It's a paid, traced call.
- **Status (2026-11-30): merged** (PR #58). `domain/drafts.py`, `brain/draft.py` (the made-up sheet and prompt `baseline-draft-1`), `brain/graph.py` (write → measure; the graph runs untraced, and each gateway attempt is traced with the run, `league:synthetic`, setup and prompt tags), `brain/recording.py` (an allowlist redactor plus an independent check before anything is written). `fh brain draft` shows a draft labelled NOT CHECKED; `fh fixtures record --draft` writes `tests/fixtures/recorded/brain/baseline_draft.json`. Neither reads the database. The contract test skips until Adam records the reply.

**A3: guardrails.** Checks run in this order: schema, facts and numbers, then allowed moves.
- The AI uses placeholders for facts, players and teams. Code fills in the values, so a correct number can't end up next to the wrong player.
- Reject typed digits, percentages, number words where practical, names typed directly, unknown IDs and moves that aren't allowed. A list of known names, passed in as plain data, also catches players who aren't on the sheet. Names containing digits use placeholders.
- Rewrites start fresh from the facts and a list of problems. They don't replay the AI's earlier thinking.
- Code always adds the required lock cards. Tests prove that a draft can't hide or reverse one.
- **Limit:** code can't check every claim made in words, such as "much better". Some harmless number words may be rejected. Start strict and measure how often that happens.
- **Time:** no extra step deadline. At most 3 attempts per league (the first write, the gateway's retry and the rewrite) × 180 seconds is 9 minutes, under the 10-minute AI step.
- **Status (2026-11-30): merged, PR #59** (ADRs 0043 and 0044). `brain/briefing.py` turns a weekly or daily sheet into placeholders, facts, move cards and lock cards; `brain/guardrails.py` checks and fills a draft and counts problems by reason; `brain/graph.py` runs write → check → one fresh rewrite and falls back to the engine-only report with its reasons, never raising; `brain/bad_drafts.py` holds the free examples. `pipeline/brain_preview.py` loads the owner's latest saved weekly sheet in a read-only transaction. `fh brain bad-drafts` is free; `fh brain preview [--league UUID]` is one paid run that Adam does by hand, and it saves nothing. The first real-data preview is deferred (2026-11-30): the dev database has no saved weekly sheet (the real ones are saved by the cloud runs, in prod). It's picked up with A6's preview log.

**A4: prompts**
- **Status (2026-11-30): built, not merged** (ADR 0045). `brain/prompts/` holds the prompt files, `manifest.toml` (each version's sha256 and why) and `setups/` (`baseline` for the writer, `brain-check` for A1's check). `prompts.render` is the only way to build a request's prompt, and the trace's `setup` and `prompt` tags come from it (`writer-draft-2`, `writer-rewrite-2`, `check-1`). `config.settings.role_model` maps a role to its model and effort. `fh brain setup` (free) lists them. Version 1 of the writer prompts is A3's text; the A2 recorded reply answers `writer-draft-1`.
- Keep prompts and setups inside `src/fantasy_helper/brain/`. The Docker image only copies `src`, so it wouldn't include the planned `evals/setups/` folder. Evals can read the packaged copies, and an ADR will record the change.
- The manifest stores each prompt's version and hash. Setups name roles and prompts, while config maps roles to models, so each setting lives in one place.
- Put stable instructions first and the sheet last. Leave caching off at first, because a shared prompt of about 2K tokens would save little.

**A5: daily sheet.** No model calls and no phone changes. **Status (2026-11-30): merged** (PR #57, ADR 0042). Real sizes and whether six moves is enough are still to be checked after the first scheduled runs.
- Add `SheetKind.DAILY` and typed daily facts, including the recap, lock choices and moves. Save them with `save_fact_sheet` (`storage/repositories/read_models.py:14`).
- Extract the move setup now in `pipeline/weekly.py` (about `:481-499`) into shared code, and reuse `engine.schedule.project_week`. Weekly results must not change.
- Score up to six valid moves individually, plus each allowed combination: at most 63 sets. A combination can't repeat an add or drop, or use more adds than are left. At each step in the AI's order, the gain must be at least the engine's minimum.
- A set's total doesn't depend on order. Each step's gain is the difference between two stored totals. Store them unrounded and round only for display. Property tests compare them with a direct engine calculation.
- The engine's own plan stays as it is. It can drop a player it added earlier, so not all of its moves will work as individual candidates.
- The combination table is saved and hashed so drafts can be replayed, but it **isn't sent to Claude**. Test the part that's sent against the existing 12K-token budget, then measure its real size. Cover leagues with no moves.
- Check whether a database constraint limits sheet kinds. Use one sheet per league and date, so an unchanged rerun keeps the same hash.
- **For B1:** settle daily and weekly ties before logging. Save `detail.week` and `detail.lineups` (`no_move`, `engine`, `baseline`) with the first stream call. The first call saved for each league, week and added player is the headline call, and daily usually runs first. If it has no lineups, it can never be graded, and a repeat can't replace it.
- **For A6:** use the stored sheet ID. Update the grader and ADR 0041 for `ai:` keys before B2 logs AI calls.

**A6: log and registry helpers.** Uses the next free migration number (0010 today).
- **Status: merged** (PR #61, 2026-12-01; ADRs 0046 and 0047, migration 0010). The table, repository, AI registry rows, grader, run costs, backup and `fh brain costs` are done. Its second step, connecting `fh brain preview` (save each attempt, reuse a matching draft for $0, the $1 limit across reruns, stop after a failed save), is built on the same branch (PR #61, 2026-12-01). The first real-data preview ran on 2026-12-10 (one points league, weekly sheet, Sonnet 5.5 at medium): about 4.4K input and 80 output tokens per attempt, $0.0193 for a draft plus one rewrite, and the rerun reused the draft for $0. The rewrite was needed because `{me}` was only a known placeholder on sheets with a matchup, though the prompts offer it on every sheet; fixed in the briefing. Still to do: preview the other two leagues and the medium-vs-low comparison.
- The new append-only table blocks updates and deletes, and has row-level security, no policies and a league link. Its typed columns cover:
  - app run ID, purpose, report kind and date, sheet ID and hash, and attempt number
  - setup, model, effort and prompt version
  - trace and run IDs, outcome, token counts and cost, including whether the cost is a worst-case estimate
- Accepted drafts are stored as JSON. `runs` rows are only written at the end, so create the app run ID early and don't make it a foreign key.
- Save each attempt in its own short transaction, right after the call. A crash could still lose that row, so the trace and the Console limit are backups. Two runs at once could also pay twice, which the Console limit caps.
- Reuse an accepted draft when the league, date, sheet, setup, model, effort and prompt version all match. This stops a rerun from paying again or leaving the AI report replaced by the engine-only one. **A reused draft can't log a new call after tip-off.**
- AI rows go through `registry/calls.py:15` (`log_call`) with the key `ai:{setup}:{date}:{engine key}`, plus `trace_id` and `fact_sheet_id`.
  - Expected value comes from the scored moves. `detail` stores the AI's rank, the attempt ID and the matching engine row's ID, if there is one.
  - The baseline is the engine's move at the same rank, or no move if there isn't one.
  - If `log_call` returns an existing row, the card shows that row's values.
- `finish_run` (`cli/_runs.py:72`) and the failure path (`:63`) record the total in `runs.model_cost_usd`. If a failed run never reached the AI step, its cost is $0.
- Add the table to `BACKED_UP` (`storage/backup.py:86`). This is only a code change, so **the daily backup stays paused**.

**A7–A8: MCP**
- Use one FastMCP server, in-process through `langchain-mcp-adapters`. `cli` or `api` passes its tools to the brain. `brain` never imports `mcp_server`.
- A7 adds `search_players`, `get_player_cards`, `get_league_context`, `get_free_agents` and `get_call_history`. Each makes one indexed query, accepts batches where useful and returns short, capped JSON. No tool can write data.
- Code sets the user and allowed leagues. The model can't.
- `get_takes` and `get_news` come later, once M5 and the news adapter provide their data.
- **A7 status: merged** (PR #68, 2026-12-07; ADR 0049). `mcp_server/server.py` (the five tools, each one SELECT in a read-only transaction, results capped at 8,000 characters), `mcp_server/scope.py` (the user and leagues, set by code), `mcp_server/client.py` (`connected_tools`: the tools as LangChain tools over in-memory MCP), `storage/repositories/tool_reads.py` (the queries) and `fh brain tools` (free; lists the tools, or runs one on the owner's leagues). Limits found: cards for players on other teams had no weekly value until ADR 0051 (the weekly run now values every rostered player), and free agents and league context are as fresh as the last weekly run.
- **A8 status: merged** (PR #69; ADR 0050). `evaluate_move` scores one to three add/drop moves, optionally from a later day this week, with `engine/move_check.py` on the week as `load_weekly` builds it (kept 15 minutes per league per server). It returns points with no move, each move's gain and started games added, all of them together, the engine's own move id when it is one, and warnings; it refuses lock-in and categories leagues. Tests check every engine move against the tool to the last bit. Not measured yet: the load time on prod-sized data (`fh brain tools evaluate_move` prints the statement count).

## Tracing

- Every attempt, including retries, is traced and tagged with the run ID, internal league ID, setup and prompt version. Never use league names as tags. For A1's made-up call, the league tag is `synthetic`.
- A separate LangSmith client reports send errors and has a time limit for sending. **A trace ID created by our app doesn't prove that LangSmith received the trace.** We only accept a draft if there were no errors and sending finished in time. A1 tests this with fake LangSmith servers.
- Ops alerts can include failure types, counts and total cost, but never league data.
- **CI smoke-trace fix:** done 2026-12-24. The smoke trace is read back with LangSmith's v2 lookup (`client.runs.retrieve`), because the old one (`read_run()`) stops working on 2027-02-15. The fix is separate, and nothing here depends on it.

## Setting up the keys (you enter every secret)

Never paste a key into chat. Don't run the paid commands through Claude Code.

**On your laptop, before trying A1**
1. Sign in to the Claude Console. You need to be an organization admin to create a workspace. Set up billing if needed.
2. [Create a workspace](https://platform.claude.com/settings/workspaces/new) just for these reports. **Don't use the Default Workspace.** Its spend limit might not count some other usage, such as the Console playground.
3. Open [Spend limits](https://platform.claude.com/settings/spend-limits). Under **Workspace limits**, choose the new workspace. Click **Set limit** next to **Monthly spend limit** and enter $25. Add an email alert if that's available.
4. Create a key for your laptop that **only works in that workspace**. Save it in Bitwarden. I haven't checked the exact buttons for this step.
5. In your own editor, open the `.env` file in your normal checkout. Set `FH_ANTHROPIC_API_KEY`, `LANGSMITH_API_KEY` and `LANGSMITH_TRACING=true`, and check `LANGSMITH_PROJECT`. EU accounts also need `LANGSMITH_ENDPOINT`. Never set `ANTHROPIC_API_KEY` for this app.
6. After you approve pushing A1, I'll check which folders have the branch open and give you exact commands that won't conflict with them. Then run this in **your own Terminal**:

```bash
uv run fh brain check
```

**In the cloud, during B2 and before the first cloud call**
1. Create a second key for the cloud in the **same workspace**. Both keys share the $25 limit but can be revoked separately.
2. The B2 PR adds a `BRAIN_SECRETS` group to `scripts/gcp-setup.sh` and `.github/workflows/deploy.yml`. Only `fh-reports` can read it, and only the `daily` job gets its secrets and `LANGSMITH_TRACING=true`. EU accounts also need the endpoint set there. The secrets don't go in the shared `REPORT_SECRETS` group, because the weekly job gets that too.
3. After review, run this from the B2 branch. It's the normal rollout step, and it creates the empty secrets and access rules:

```bash
scripts/gcp-setup.sh infra
```

4. In your own Terminal, enter each value at the hidden prompt. **Do this before merging, because a deploy fails if a secret is empty.**

```bash
scripts/gcp-secrets.sh fh-anthropic-api-key
```

```bash
scripts/gcp-secrets.sh fh-langsmith-api-key
```

5. You merge, and we check the deploy and the next scheduled run. These keys never go in GitHub's `prod` environment. CI's LangSmith secret is separate. B2 also fixes the outdated instructions in `docs/runbooks/m3-account-setup.md`.

After the deploy that adds A6's table, you'll also need to rerun `scripts/readonly-setup.sh` so `scripts/fh-sql.sh` can read production costs. I'll give you the exact steps then. `scripts/fh-prod.sh` won't allow any new commands.

## Testing and cost

**CI makes no live model calls.**
- Tests never see real keys. A new test fixture also blocks connections outside this computer.
- Logic tests use fake executors. Request tests send the real client to a fake local server, which checks the exact request.
- Tests cover refusals, cut-off or invalid output, API errors, timeouts, missing usage, prices, spending limits, trace failures and time limits. Later PRs add bad drafts, tip-off, rollback and reruns.
- Property tests cover number checks and move combinations.
- A redacted real response must be recorded and tested before B2 connects the brain to the pipeline.

**How cost is recorded:** code uses the API's token counts and dated prices, with `Decimal` and no double-counting of cached tokens. A report's cost is the sum of its attempts, including failed ones. A reused draft adds nothing. The run stores the total. A worst-case amount is labelled as an estimate, not as actual spending.

**Before each call:** code calculates the most it could cost and stops if that could go over $1. For input, it counts one token per UTF-8 byte of the prompt and schema, plus 2,000 for overhead. For output, it uses the full `max_tokens`. A1 compares this limit with real usage. If usage ever exceeds it, calls stop until it's fixed. If usage is missing, the attempt counts at its maximum cost, unless the API rejected the request with a 4xx error.

**Estimated daily cost:** three leagues, with one draft each. Prices were [checked on 2026-12-24](https://platform.claude.com/docs/en/about-claude/pricing.md).

| Model | Input / output, per million tokens | Estimated cost per day |
|---|---|---|
| **Sonnet 5.6** (chosen) | $2 / $10 | **$0.20–0.29** |
| Opus 5.6 | $4 / $20 | $0.40–0.58 |
| Haiku 5.5 (prompts up to 100K tokens) | $0.10 / $0.50 | $0.01–0.015 |

- **These sizes are assumptions, not measurements:** about 18K input tokens and 3–6K output tokens per league. Thinking counts as output. We'll replace them with real numbers from A1, A3 and A5.
- For Sonnet, that's **$0.07–0.10 per report** and about **$6–9 a month**. If every draft needs a rewrite, the high estimate is about **$0.61 a day, or $18 a month**. Extra retries would cost more. Previews cost extra and count toward the $25.

## What comes after lane A

**Lane B needs:** the gateway and trace results (A1), drafts and the graph (A2), guardrails and fallback (A3), setup and prompt versions (A4), daily sheets and scored moves (A5), and the log and registry helpers (A6). It doesn't need MCP for the nightly report.

- **B1: engine moves in the daily report, without AI.** Log them through the registry with the existing weekly keys. The daily job runs first, so it usually logs a move first. The weekly job then finds that row and doesn't add another. You'll see the new cards on your phone. Needs A5.
  - **Status (2026-12-07): merged** (PR #67; ADR 0048, no migration). `pipeline/stream_calls.py` builds each streaming call for both runs; `pipeline.daily` logs the engine's plan in its own savepoint and puts "Engine plan" move cards (`reports/moves.py`) before the recap. Both runs now plan from the week sorted by player ID, so a tie names the same drop. A failure to log the moves is a warning; the recap, report and sheet still ship. Nothing in `web/` changes.
- **B2: connect the brain.** This includes the cloud keys and rollout. Needs A3–A6, B1 and a recorded response.
  - In `cli/run.py`, the AI step goes after `run_to_completion` (`:85-100`), which commits the engine's work, and before the page is built (`:103`).
  - Use one short transaction per league to check tip-off again, log the AI rows and replace the report. If it fails, the engine-only report stays. Update `result.reports` too, so the page and push match.
  - **Dry runs make no model calls.** A fallback adds a warning without failing the run. Check how the phone app shows AI reports, and label the new cards.
  - The five-morning count starts after this.
  - **Status: merged and deployed 2026-12-24** (PR #81; ADR 0052, no migration). `pipeline/brain_report.py` is the step, `reports/ai.py` the cards, `pipeline/writer_runs.py` what previews and reports share. Off by default (`--ai`, or `FH_DAILY_AI`, which only the cloud's daily job sets). `fh brain preview --daily` tries it on a saved daily sheet. Picks are saved with their lineups, so they can be graded. On 2026-12-24 Adam compared medium and low effort on one league (about $0.053 against $0.047, both needing a rewrite for the same reason, since loosened: ADR 0044) and recorded a new reply, which passes the guardrails. Medium stays for now. The league that had failed its rewrite then passed its preview. The first cloud run with Claude is due on 2026-12-25 at 6:17 AM Eastern. How to turn it off, and what each warning means: [runbooks/ai-reports.md](runbooks/ai-reports.md).
- **The rest of lane B:** the remaining call types, follow detection, preflight checks and the news adapter. Follow detection counts an AI and engine pair once. Each piece gets its own brief. If one changes the calls in the report, finish it before starting the five-morning count. Planned 2026-12-25, in this order: the checks, saved news, news in the report, the five-morning count, and follow detection during it.
  - **Remaining call types:** nothing to build. Every move, lock and chance-to-win call shown is already logged, and a test now fails if one isn't.
  - **Preflight checks:** built 2026-12-25 (ADR 0057, no migration). `pipeline/preflight.py` holds a league's calls when its data fails; the `checkup` skill counts the good mornings.
  - **Player news, saved:** built 2026-12-25 (ADR 0058, migration 0014). `pipeline/news.py` saves RotoWire's notes from ESPN's feed each morning. Nothing shows them yet: that is the next PR.

**Work that can run in parallel, in separate worktrees**

| Work | Can run alongside | Why |
|---|---|---|
| A5 (`facts`, `engine`, `pipeline`) | A1–A4 | They use `brain`, drafts and the CLI. Agree on any change to `domain/facts.py` first. |
| A7 (`mcp_server`, read queries) | Work on `brain` | Only if the query files don't overlap. A7 and A5 can't both edit `read_models.py` at once. |
| News adapter (`adapters`) | A1–A4 | Only until it needs shared tables or `pipeline`. |

- **One PR at a time may change each of these:** `pyproject.toml`/`uv.lock`, `cli/main.py`, `config/settings.py`, `tests/conftest.py`, `cli/run.py` and `cli/_runs.py`, `pipeline/daily.py`, `pipeline/weekly.py`, `storage/tables.py`, `read_models.py`, and migration and ADR numbers.
- A3 and A4 both change the graph, so do them one after the other. The same goes for A5, B1 and B2, which all change the daily job.

**M4b (chat)**
- **M5's take storage** is needed first and can start now as a separate piece. Coordinate its migration number and shared files.
- **The chat backend** can start after A1 and A7. It also needs streaming added to the gateway.
- **The full chat feature** also needs take storage with a confirmation step, plus the live API and app. `fh-api` is open to the internet, so chat needs its own key, workspace and monthly limit, and a decision on keeping the API always warm.
- It doesn't need to wait for AI reports, M5's signals, grading or the beta. Tools stay read-only. Code saves a take only after you confirm it, and remarks you don't confirm become ungraded notes.

## Order of work

1. **A1**, then your made-up call. A5 can start alongside it. **Done:** A1 merged (PR #56), and the made-up call ran by hand on 2026-11-30 and came out clean.
2. **A2**, then you record a response.
3. **A3** (merged). Your first preview of a real weekly sheet is deferred to A6.
4. **A4** (merged, PR #60). Comparing medium with low effort on daily sheets waits for A6: `fh brain preview` loads only saved weekly sheets, and the real-data preview moved to A6.
5. **A6**. **A7** can overlap with it if they don't share files, then **A8**. Neither holds up the morning report.
6. **B1**, then **B2**. Finish any other lane B work that changes the report's calls, then start the five-morning count.

## ADRs to write

Write one ADR per choice, in the PR that makes it. The next number is 0038, but recheck before using it because 0035 and 0036 may be reserved. Extend an existing ADR if it already covers the choice.

| PR | Choices |
|---|---|
| A1 | (1) One model gateway with limited attempts. (2) A trace failure means no AI draft. (3) Spending limits. |
| A3 | (4) The AI chooses moves but can't change locks, and confidence uses set levels. (5) Number checks use placeholders. |
| A4 | (6) Prompts and setups ship inside the package. |
| A5 | (7) Saved daily sheets include scored move combinations. |
| A6 | (8) AI and engine calls have separate rows, and how repeats count. (9) The attempt log and draft reuse. |
| A7 | (10) MCP tools are passed in from above. |
| B2 | (11) The AI step runs after the engine's work is committed. |

## Brief: A1

**Goal.** Add the app's only route to Claude, plus `fh brain check`, which makes one traced, cost-limited call using made-up data. Later model features will depend on these safety rules. **Never run the live call, read `.env`, or ask for or use a key.**

**Read first**
- `observability/tracing.py:18-37` has `configure_tracing` and `make_client`. Nothing in `src` calls `configure_tracing` yet. Don't change `send_smoke_trace` (`:45-71`).
- `config/settings.py:41-44` has the LangSmith settings and `:94-95` has the Claude key. Settings are loaded by alias.
- `cli/main.py:14` and `:51-57` show how commands are registered. See also `cli/_common.py`, including `fail`.
- Read the import contracts in `pyproject.toml` (about `:88-135`), the settings fixture in `tests/conftest.py`, and ADRs 0001, 0004, 0010 and 0015.
- Except for `pyproject.toml` and `tests/`, these paths are under `src/fantasy_helper/`.

**Files to add or change**
- `brain/gateway.py`: the executor protocol, frozen request, usage, attempt and result types, outcomes, and the attempt logic.
- `brain/live.py`: the only place that creates `ChatAnthropic`. A test enforces this.
- `brain/pricing.py`: dated prices for the three models in the cost table, using `Decimal`. Take the full rates from the pricing page linked there, including cache reads and 5-minute and 1-hour cache writes. Include Haiku's higher rates above 100K total input tokens. Don't call a model that has no price.
- `brain/budget.py`: calculates the maximum cost, reserves it before each attempt, then replaces it with the actual cost.
- `brain/check.py`: a small made-up sheet, a short prompt and a small answer schema. Don't use any real players, teams, leagues or data. This isn't `ReportDraft`.
- `cli/brain.py`: `fh brain check [--effort low|medium]`, registered in `cli/main.py`.
- `observability/tracing.py`: a separate client that reports send errors, plus a time-limited send.
- `config/settings.py` and `.env.example`: add `FH_BRAIN_MODEL` (`claude-sonnet-5-6`), `FH_BRAIN_EFFORT` (`medium`) and `FH_BRAIN_RUN_LIMIT_USD` (`1.00`). Reject invalid effort values and limits of $0 or less.
- `pyproject.toml` and `uv.lock`: add `anthropic`, `langchain-core` and `langchain-anthropic`. Version 1.7.13 of the last one was the latest found on 2026-11-29. Use only as many type-checking exceptions as needed. Don't add LangGraph or MCP yet.
- Add tests, the three A1 ADRs and their index entries, the command in `CLAUDE.md`, and the laptop key steps in `docs/runbooks/accounts-and-secrets.md`.

**How it must work**
1. **Before any call:** require the Claude key, working tracing settings, a known price and enough budget. If anything is missing, return a typed outcome without making a call.
2. **Request:** pass the key and `https://api.anthropic.com` explicitly, so `ANTHROPIC_*` environment variables can't change either one.
   - Use the exact model ID, explicit effort, `max_tokens=16000`, a 180-second timeout and `max_retries=0`.
   - Use `with_structured_output(..., method="json_schema", include_raw=True)`.
   - Don't send sampling values, prefill, forced tools, `budget_tokens`, fallback models or cache settings. Leave `thinking` out, so Sonnet uses its default, adaptive thinking.
   - Check that the schema sent has no unsupported limits.
3. **Response:** check `stop_reason` before reading the content. Give refusals, cut-off output, any other unexpected stop reason and invalid output separate outcomes. Record usage for all of them. Then check the answer locally with Pydantic.
4. **Retries:** retry at most once, and only after a 429, a 5xx or a connection error other than a timeout. Honor `retry-after` if it's 30 seconds or less. If it's longer, don't retry. Never retry a timeout, another 4xx, a refusal or bad output. Let the caller set a lower attempt limit. Before a retry, check its budget and confirm that the previous trace was sent. Pass in the clock and sleep function for tests.
5. **Cost:** follow "Testing and cost" above. Cover uncached input, cache reads, both kinds of cache write and output, and count each token only once. Don't release the reserved amount if usage is missing, except after a 4xx rejection. If actual input is higher than the estimate, return a clear failure and make no more calls.
6. **Tracing:** give each attempt its own run ID and record its trace ID. The LangChain model run must be in the same trace **and use the separate client**. Add the required tags, using `synthetic` for the league, and make sure sampling can't drop traces.
   - After **every** attempt, including failed ones, send the trace within 15 seconds. On a send error, timeout or unsent data, discard the answer, keep the attempt's cost and original outcome, and make no more calls.
   - Don't read the trace back. Make sure an error from one attempt can't be blamed on another.
7. **Privacy:** logs and errors can include the error type, status and request ID. They must never include keys, prompts, answers or the provider's error text.
8. **Command:** show the model, effort and maximum cost for one attempt and for the whole check, including a possible retry. Explain that it sends made-up data to Anthropic and LangSmith, and ask before continuing, with no as the default. There's no option to skip the question.
   - Then show the outcome, each attempt's trace ID, tokens, time and cost, and the total cost. Mark worst-case amounts. Compare actual input with the estimate. Show the checked answer only if the call succeeded and its trace was sent.
   - Exit with a non-zero code on failure. Don't write to the database or send phone events.

**Check these on the installed packages. Don't guess.** Check `include_raw`, effort, timeout, `max_retries`, usage fields, stop reasons, error types, `httpx2` compatibility, and the exact schema and request sent. For LangSmith, check that its client works with `tracing_context`, that the error callback catches rejected sends, and how a timed-out send is reported. Also check for dropped or unsent data. **If a trace failure can't be detected reliably, stop and report it. Don't weaken the rule.** You can choose another documented way to get the raw response, as long as it still uses `json_schema`.

**Import rules.** `brain` can't import `storage`, `adapters`, `identity`, `sqlalchemy` or `httpx`, even indirectly through our own modules. It can use `observability.tracing` and `observability.logs`. It can't use `observability.events`, `alerts` or `healthchecks`, because they lead to `httpx`. Don't weaken any contract. If `lint-imports` fails on an allowed import, stop and report it.

**Tests**
- Use fake executors to test every outcome, the retry rules and attempt limit, and the rule that nothing is called when setup or budget checks fail. Also cover missing usage, every price type, both sides of Haiku's 100K limit, rounding and input above the estimate.
- Use a fake Claude server on `127.0.0.1` to check the exact request. Set misleading `ANTHROPIC_*` variables and prove they're ignored. Prove there are no hidden retries. Only tests may change the server address.
- Use fake LangSmith servers that accept, reject and hang. Check that the model run is in the right trace, and that rejected or hung sends discard the answer, keep its cost and prevent a retry.
- Test the command with a fake executor. Cover saying no, success and failure, and prove that keys and provider error text never appear.
- Add an automatic fixture that blocks non-local connections but allows local test servers and the test database. Also test the fixture. If an existing test needs outside access, report it instead of adding an exception.

**Checks** (keep the output short):

```bash
uv sync
```

```bash
uv run pytest -q 2>&1 | tail -30
```

```bash
uv run ruff check . && uv run ruff format --check .
```

```bash
uv run mypy 2>&1 | tail -30
```

```bash
uv run lint-imports 2>&1 | tail -30
```

Also run `uv run fh brain check --help`, which makes no model call. Report any database tests that were skipped because `FH_TEST_DATABASE_URL` wasn't set.

**Not part of A1:** real league data, `ReportDraft`, LangGraph, prompt files, database changes, pipeline or cloud changes, recording a response, or the smoke-trace fix. Don't commit, push or open a PR.

**Done when:** everything above works and all checks pass. Report the package findings with evidence, the files changed, the test results, and anything skipped or uncertain. After you approve the push, you run the made-up call **before merging**. A1 is ready to merge once that call succeeds, its trace appears in LangSmith, the token counts match and the cost is correct. The app never reads the trace back, so check for it in LangSmith yourself.

## Checking the whole thing

1. **A1 (done by hand on 2026-11-30, clean):** compare the terminal's trace ID and token counts with LangSmith, and check the cost against the prices above. The Console's usage totals are another check, but may lag. Turn tracing off and confirm that no call is made.
2. **A3:** run the bad-draft examples. Preview a real sheet and compare every number with it. Confirm that nothing is saved. (The real-sheet preview is deferred to A6: dev has no saved weekly sheet.)
3. **A5:** check every combination against the engine, confirm that weekly results haven't changed, and measure the sheets.
4. **A6:** repeat a preview and confirm there's no new charge. Test the spending limit, a failed log save and a rerun after tip-off in the test database.
5. **A7–A8:** check each tool's query count, size limit and allowed leagues. Confirm that no tool can write, and compare `evaluate_move` with the engine.
6. **B2, before rollout:** use fakes to test a refusal, timeout, trace failure, spending stop and failed save. The engine-only report must survive each one. After a successful run, the saved report, page and push must match. A dry run must make no calls.
7. **After rollout, each morning:** check the arrival time, AI or fallback status, registry rows and trace IDs. Make sure every attempt is in the log, and that each report's cost and the run total add up. Compare the trace IDs with LangSmith.

## Still to confirm

- **In A1:** the made-up call ran by hand on 2026-11-30 and came out clean. Still open: real token use and response times, and whether the maximum-cost estimate is high enough (no measured numbers recorded yet).
- **In the Console:** the exact steps to create a key, and which error appears at the monthly limit. Any API error leads to the engine-only report, so reports are safe either way.
- **In A5:** real daily sheet sizes, and whether six moves is the right maximum.

Sources checked on 2026-11-29: [prices](https://platform.claude.com/docs/en/about-claude/pricing.md), [workspaces and spend limits](https://platform.claude.com/docs/en/manage-claude/workspaces.md), and the `langchain-anthropic` package details and docs. Other model and API rules came from the bundled Claude API guide and weren't checked live. A1 tests the request we send, and your made-up call confirms that the API accepts it.

## What the approval covers

The approval covers this plan. **It doesn't approve a paid call.** Each one needs its own OK from you, and so does starting A1.
