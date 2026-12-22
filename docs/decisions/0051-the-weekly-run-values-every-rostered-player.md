# ADR 0051: The weekly run values every rostered player

**Status:** Accepted · 2026-12-07 · amends ADR 0049 (its limit on rival cards); keeps ADR 0020 (hot reads come from read models); M4, after A7

## Decision

The weekly run saves a `league_player_values` row for every rostered player in the league, not only for my players and the free agents it looked at. The tool server's player cards (`get_player_cards`) then show `this_week` for a player on any team, not null.

- **`load_weekly(..., all_teams=True)`** also builds every other rostered team into `WeeklySheet.others` (every team but mine and the opponent). Only the weekly run asks for it. The daily run doesn't, so it pays nothing.
- **No new query.** `load_weekly` already loaded projections, box scores and profiles for every rostered player, because it builds its id list from all rosters plus free agents. The added work is each rival game's distribution and each team's lineup projection.
- **Rivals are valued the way mine are.** Games left and per game come from the same `WeekPlayer`. Startable games come from projecting that team's own lineup with `_project`, which is the path the opponent already took. Lock-in rivals get the opponent's handling of locks we weren't told about (ADR 0037). Value over replacement is computed in points leagues against the same free agent baseline (`StreamSetup.vor_of`), and categories leagues still get none (P9).
- **The table and the tools don't change.** There's no migration, because the table already has `team_external_id` and `slot`. Cards already left-join it. `get_free_agents` filters to `team_external_id IS NULL`, so a rival's row never shows up as a free agent.

## Why

ADR 0049 found the gap: a card for a player on another team said who held him and showed his recent games, with `this_week` null. The chat buddy (M4b) will be asked about trade targets and opponents' players, and a null value would make it either refuse or guess. Rule 1 says code computes every number, so the value has to be in the read model.

The cost is small. On made-up 12-team rosters (2026-12-07), lineups for 12 teams take about 1.5 ms in a points league. The extra game distributions, about 150 players with about 4 games each, are fewer than the free agent pool already costs. In a lock-in league, each rival runs the 4,000-run lock-in simulation, which adds about 0.7 s per league per weekly run. The table gets about 130 more rows per league, and it is replaced every run.

## Rejected

- **Computing a value on demand inside the tool.** That breaks ADR 0020 (one indexed read per tool call, from a read model). It would also pull the engine, projections and box scores under `mcp_server`, and make each card call run a simulation.
- **Valuing rivals in the daily run as well.** Cards read the weekly run's values, like free agents do, so the daily run would only pay for nothing.
- **Leaving lock-in rivals without startable games or a simulation.** That saves 0.7 s a day, and in return their cards would read differently from everyone else's.
