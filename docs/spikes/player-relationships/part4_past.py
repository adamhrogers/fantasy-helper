"""Offline spike, extra check (README.md here): part 4 on past seasons, with Sleeper's own archive.

    cd docs/spikes/player-relationships
    uv run --with pandas --with pyarrow python part4_past.py DATA_DIR CACHE_DIR

Sleeper re-saves a week's projections after the week ends, so when each number was last set can't
be checked. Treat them as the provider's final word, the hardest version to improve on.
"""
# ruff: noqa: T201

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from experiment import leagues, load, pair_effects, prior
from part4 import score

from fantasy_helper.adapters._http import make_client
from fantasy_helper.adapters.sleeper import public as sleeper
from fantasy_helper.adapters.sleeper.mapper import STATS as SLEEPER_STATS
from fantasy_helper.engine.scoring import projected_points
from fantasy_helper.identity.names import normalize_name


def week(cache, season, number):
    path = Path(cache) / f"{season}_{number}.json"
    if not path.exists():
        with make_client() as client:
            path.write_bytes(sleeper.week_projections(client, str(season), number).body)
        time.sleep(0.3)
    return json.loads(path.read_text())


def projections(cache, season, rules, last_day):
    rows = []
    for number in range(1, 27):
        for r in week(cache, season - 1, number):
            if r["date"] > last_day or not r.get("player"):
                continue
            stats = {SLEEPER_STATS[k]: v for k, v in r["stats"].items() if k in SLEEPER_STATS}
            name = f"{r['player'].get('first_name')} {r['player'].get('last_name')}"
            rows.append({
                "name": normalize_name(name), "date": r["date"],
                "games": 1.0 if r["stats"].get("pts") is not None else 0.0,
                "minutes": r["stats"].get("sp", 0.0) / 60, "changed": r.get("updated_at"),
                **{"proj_" + n: projected_points(stats, s) for n, s in rules.items()},
            })  # fmt: skip
    return pd.DataFrame(rows).drop_duplicates(["name", "date"], keep=False)


def main(folder, cache):
    Path(cache).mkdir(exist_ok=True)
    rng = np.random.default_rng(20261222)
    rules = leagues()
    metrics = ["min", *rules]
    data = {s: load(folder, s, rules) for s in (2024, 2025, 2026, 2027)}
    seasons = (2024, 2025, 2026)
    effects = {s: pair_effects(data[s], metrics, min_out=5, strict=True) for s in seasons}
    for season in (2025, 2026, 2027):
        train = pd.concat([effects[s] for s in effects if s < season])
        effect = {m: {k: v[0] for k, v in prior(train, m).items()} for m in metrics}
        d = data[season].copy()
        d["name"] = d.athlete_display_name.map(normalize_name)
        d["date"] = d.day.dt.strftime("%Y-%m-%d")
        d["team"] = d.team_id
        p = projections(cache, season, rules, d.date.max())
        x = d.merge(p, on=["name", "date"], how="left")
        found = x[x["min"] >= 12].games.notna().mean()
        print(f"\n===== {season - 1}-{season % 100} ===== {found:.0%} of 12+ minute games matched")
        x["proj_min"], x["played"] = x.minutes_y, 1
        x["minutes"] = x.minutes_y

        # Regulars on the team who didn't play and whom the provider had at no stats that day.
        sitting = set(map(tuple, p[p.games == 0][["name", "date"]].to_numpy()))
        games = d.drop_duplicates(["team", "game_id"])[["team", "game_id", "day", "date"]]
        outs = []
        for (team, a), g in d.groupby(["team", "athlete_id"]):
            g = g.sort_values("day")
            for t in games[games.team == team].itertuples():
                if t.game_id in set(g.game_id) or not g.day.min() < t.day < g.day.max():
                    continue
                past = g[g.day < t.day]
                if len(past) < 8 or past["min"].mean() < 24:
                    continue
                if (g.name.iloc[0], t.date) in sitting:
                    since = (t.day - past.day.max()).days
                    outs.append((t.game_id, team, a, g.pos.iloc[0], since))
        outs = pd.DataFrame(outs, columns=["game_id", "team", "a", "a_pos", "days_since"])
        print(f"{len(outs)} regular absences the provider knew of, {outs.a.nunique()} players")
        score(x, outs, effect, metrics, rng)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
