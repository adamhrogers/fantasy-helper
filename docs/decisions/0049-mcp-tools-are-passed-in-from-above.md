# ADR 0049: MCP tools are passed in from above

**Status:** Accepted · 2026-12-07 · builds on ADR 0020 (hot reads), architecture §7.4 (one read-only MCP server); M4 A7

## Decision

The brain reaches our data only through one read-only FastMCP server that runs in the same process. `cli` or `api` builds it, opens it and hands its tools to the brain as LangChain tools. The brain never imports `mcp_server`.

- **Five tools in v1:** `search_players`, `get_player_cards`, `get_league_context`, `get_free_agents` and `get_call_history` (`mcp_server/server.py`). `evaluate_move` is A8. `get_takes` and `get_news` wait for M5 and the news adapter.
- **One query per call.** Each tool's read is one SELECT in `storage/repositories/tool_reads.py`. Batches go into the same statement: a card for 15 players, with who holds each one, the weekly run's value, the latest injury and the last five box scores, is a single statement built from lateral joins.
- **Read-only twice over.** There are no write tools. On top of that, each call opens its own transaction, starts it with `SET TRANSACTION READ ONLY` and rolls it back, so Postgres refuses a write even if one were added by mistake. Every tool also carries MCP's `readOnlyHint`.
- **Code sets the scope.** `ToolScope` holds the user and their leagues, with each league's current rules. It is loaded once, when the server is built. No tool takes a user id. A `league_id` that isn't in the scope, or isn't a valid id, is refused before any query runs, and the refusal lists only the scope's own league ids. With one league, `league_id` can be left out.
- **Short, capped results.** Results are compact JSON of at most 8,000 characters (about 2K tokens). Over that, the longest list loses items from its end and the result says `"truncated": true`. Lists are sorted best or newest first, so what's dropped matters least. Per-call limits: 10 names, 15 cards, 25 free agents, 30 calls. Injury notes, which are provider text, are cut to 120 characters.
- **Numbers come from code (rule 1) and from the league's own scoring (rule 9).** A recent game shows league points in a points league, computed by `engine.scoring.game_points` from the rules in the scope. In a categories league it shows the stats the league's categories use instead.
- **Names are matched in Python.** `search_players` reads every player's name in one query and matches with `identity.names.normalize_name`, so "jokic" finds "Jokić" and "pj washington" finds "P.J. Washington Jr.". The table holds about a thousand short rows, and matching accents in SQL would need a Postgres extension.
- **`mcp` stays on 1.x** (`>=1.30,<2`), because `langchain-mcp-adapters` 0.3.2 needs `mcp<2`. Dependabot's major-version ignore (ADR 0024) already holds it there.
- **`fh brain tools`** lists the tools without touching the database. With a tool's name and JSON arguments, it runs that one tool on the owner's leagues through the same MCP and LangChain path the brain will use, and prints the result, the number of SELECTs and the size. It's free, because no model is involved.

## Why

- Every tool call costs a model round trip of 1 to 3 seconds. Few, coarse, batched tools with one fast query each keep a chat turn quick (ADR 0020).
- Passing tools in keeps the brain's contract intact: it sees FactSheets and tools, never storage. It also keeps the choice of which user and which leagues with code, where a prompt injection in news text can't change it.
- A read-only transaction doesn't rely on reviewers spotting a write in a query function.
- Going through the real MCP client in tests and in `fh brain tools` checks the path chat will use, not a shortcut around it.

## Rejected

- **Tools as plain LangChain functions with no MCP server.** It would be simpler today, but architecture §7.4 chose one MCP server so the same tools can later be served to other clients. The in-memory transport costs almost nothing.
- **A server in its own process, over stdio or HTTP.** It would add another deploy, another network hop and its own sign-in, for no gain while the only client runs in the same process.
- **The model passing a user id, or any league id it likes.** That would make the scope something a model can talk its way around.
- **A trigram index or `unaccent` for name search.** Each needs a Postgres extension and a migration, for a table small enough to read whole.
- **`mcp` 2.x.** The LangChain adapter doesn't support it yet.

## Consequences

- `league_player_values` holds only my players and the free agents the weekly run looked at. A card for a player on another team shows who holds him and his recent games, with `this_week` set to null. Valuing every rostered player would be a change to the weekly run, not to the tools. **Amended by [ADR 0051](0051-the-weekly-run-values-every-rostered-player.md) (2026-12-07):** the weekly run now values every rostered player, so rival cards show `this_week` too.
- Free agents and league context are as fresh as the last weekly run (each result carries its `as_of`). Players picked up since then are left out of `get_free_agents`, using the latest saved rosters.
- Call history leaves out shadow calls (never shown to the user) and has no grades yet, since grades aren't saved (ADR 0041).
- The chat backend (M4b) opens `mcp_server.client.connected_tools` around a conversation and passes the tools to its graph. The nightly report makes no tool calls (architecture §5.4).
