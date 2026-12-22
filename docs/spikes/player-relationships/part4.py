"""Offline spike, part 4 (README.md here): do absence effects improve the saved projections?

    cd docs/spikes/player-relationships
    uv run --with pandas --with pyarrow python part4.py DATA_DIR EXPORT_FILE

EXPORT_FILE is what part4_export.sql returned.
"""
# ruff: noqa: T201

import sys

import numpy as np
import pandas as pd
from experiment import COLUMNS, interval, leagues, load, pair_effects, prior

from fantasy_helper.engine.scoring import projected_points

SITTING = {"out", "suspended"}
STATS = ["points", "rebounds", "assists", "steals", "blocks", "turnovers",
         "three_point_field_goals_made", "field_goals_made", "field_goals_attempted",
         "free_throws_made", "free_throws_attempted"]  # fmt: skip
FIELDS = ["row", "moment", "athlete_id", "game_id", "date", "team", "played", "espn_status",
          "sleeper_status", "status", "hours", "games", "minutes", *STATS]  # fmt: skip


def read_export(path):
    with open(path) as f:
        lines = [x.strip().split(",") for x in f if x.startswith("row,")]
    d = pd.DataFrame(lines, columns=FIELDS).drop(columns="row")
    for c in ("athlete_id", "game_id", "played", "hours", "games", "minutes", *STATS):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d["day"] = pd.to_datetime(d.date)
    return d


def score(x, outs, effect, metrics, rng):
    """x: one row per player and game, actual and projected. outs: the regulars known to be out."""
    # Our saved Sleeper rows have no projected minutes. Then use his own average before that day.
    size = x.minutes if x.minutes.notna().any() else x["before"]
    if x.minutes.isna().all():
        metrics = [m for m in metrics if m != "min"]
    x = x[(x.played == 1) & (x.games > 0) & (size >= 12) & x["min"].notna()]
    m = x.merge(outs, on=["game_id", "team"])
    m = m[m.a != m.athlete_id]
    same = m.pos == m.a_pos
    for metric in metrics:
        m["add_" + metric] = np.where(same, effect[metric][True], effect[metric][False])
    keys = ["game_id", "team", "athlete_id"]
    total = m.groupby(keys).agg(**{f"add_{k}": (f"add_{k}", "sum") for k in metrics},
                                fresh=("days_since", "min"),
                                a=("a", "min")).reset_index()  # fmt: skip
    hit = x.merge(total, on=keys)
    rest = x.merge(outs[["game_id", "team"]].drop_duplicates(), on=["game_id", "team"],
                   how="left", indicator=True)  # fmt: skip
    rest = rest[rest._merge == "left_only"]
    groups = {"all": hit, "out a week or less": hit[hit.fresh <= 7], "longer": hit[hit.fresh > 7]}
    for metric in metrics:
        gap = rest[metric] - rest["proj_" + metric]
        print(f"\n{metric}: actual minus projection with every regular available "
              f"{gap.mean():+.2f} (n={len(gap)})")  # fmt: skip
        for label, h in groups.items():
            if h.a.nunique() < 5:
                print(f"  {label}: too few ({h.a.nunique()} absent regulars)")
                continue
            left = h[metric] - h["proj_" + metric]
            add = h["add_" + metric]
            e = pd.DataFrame({"a": h.a, "projection": left.abs(), "plus": (left - add).abs()})
            print(f"  {label:18} n={len(h)}, {h.a.nunique()} absent regulars; actual minus "
                  f"projection {left.mean():+.2f}, effect says {add.mean():+.2f}; error "
                  f"{e.projection.mean():.3f} -> {e['plus'].mean():.3f}, improvement "
                  f"{interval(e, 'plus', 'projection', 'a', rng)}")  # fmt: skip


def main(folder, export):
    rng = np.random.default_rng(20261222)
    rules = leagues()
    metrics = ["min", *rules]
    past = [pair_effects(load(folder, s, rules), metrics, min_out=5, strict=True)
            for s in (2024, 2025, 2026)]  # fmt: skip
    effect = {m: {k: v[0] for k, v in prior(pd.concat(past), m).items()} for m in metrics}
    print("effect added, same / other position:",
          {m: (round(e[True], 2), round(e[False], 2)) for m, e in effect.items()})  # fmt: skip

    actual = load(folder, 2027, rules)
    position = actual.groupby("athlete_id").pos.first()
    everything = read_export(export)
    for moment, x in everything.groupby("moment"):
        print(f"\n===== {moment} saved projection =====")
        one_moment(x.copy(), actual, position, effect, metrics, rules, rng)
    for both_times in (False, True):
        fresher(everything, actual, position, effect, rules, rng, both_times=both_times)


def fresher(everything, actual, position, effect, rules, rng, *, both_times):
    """When a regular was ruled out after the morning pull, how much does the later pull help?"""
    keys = ["athlete_id", "game_id"]
    scoring = rules["espn"]
    x = everything.copy()
    x["points_projected"] = [
        projected_points({stat: getattr(r, column) for stat, column in COLUMNS.items()}, scoring)
        for r in x.itertuples()
    ]
    both = x[x.moment == "last"].merge(
        x[x.moment == "morning"], on=[*keys, "team"], suffixes=("", "_morning")
    )
    regular = actual.groupby("athlete_id")["min"].agg(["mean", "count"])
    regular = set(regular[(regular["mean"] >= 24) & (regular["count"] >= 8)].index)
    played = both.merge(actual[[*keys, "espn"]], on=keys)
    if both_times:
        played = played[(played.games > 0) & (played.games_morning > 0)]
    else:  # a row with no stats, "not expected to play", counts as a projection of 0
        played = played[played.games.notna() & played.games_morning.notna()]
    late = both[
        both.status.isin(SITTING)
        & ~both.status_morning.isin(SITTING)
        & (both.played == 0)
        & both.athlete_id.isin(regular)
    ].drop_duplicates(["game_id", "team"])[["game_id", "team", "athlete_id"]]
    late = late.rename(columns={"athlete_id": "a"})
    h = played.merge(late, on=["game_id", "team"])
    h = h[h.a != h.athlete_id]
    rest = played.merge(late, on=["game_id", "team"], how="left")
    rest = rest[rest.a.isna()].assign(a=lambda d: d.team)
    print(f"\n===== ruled out after the morning pull: {len(late)} team games =====")
    print("players projected to play both times" if both_times else "every player who played")
    if h.a.nunique() < 5:
        print("too few")
        return
    for label, g in (("teammates of the late absence", h), ("every other team game", rest)):
        left = g.espn - g.points_projected_morning
        same = g.athlete_id.map(position) == g.a.map(position)
        add = np.where(same, effect["espn"][True], effect["espn"][False])
        e = pd.DataFrame(
            {
                "a": g.a,
                "morning": left.abs(),
                "last": (g.espn - g.points_projected).abs(),
                "plus": (left - add).abs(),
            }
        )
        print(
            f"{label}: n={len(e)}, {e.a.nunique()} clusters; actual minus morning projection "
            f"{left.mean():+.2f}, minus last {(g.espn - g.points_projected).mean():+.2f}; error "
            f"morning {e.morning.mean():.3f}, last {e['last'].mean():.3f}, improvement "
            f"{interval(e, 'last', 'morning', 'a', rng)}"
        )
        if g is h:
            print(
                f"  morning plus our effect {e['plus'].mean():.3f}, improvement over morning "
                f"{interval(e, 'plus', 'morning', 'a', rng)}; last over that "
                f"{interval(e, 'last', 'plus', 'a', rng)}"
            )


def one_moment(x, actual, position, effect, metrics, rules, rng):
    print(f"{len(x)} rows, {x.game_id.nunique()} games, {x.day.min():%F} to {x.day.max():%F}; "
          f"{x.games.notna().mean():.0%} have a projection, "
          f"median {x.hours.median():.1f} h old")  # fmt: skip
    for name, scoring in rules.items():
        x["proj_" + name] = [
            projected_points(
                {stat: getattr(r, column) for stat, column in COLUMNS.items()}, scoring
            )
            for r in x.itertuples()
        ]
    x["proj_min"] = x.minutes
    x = x.merge(actual[["athlete_id", "game_id", *metrics]], on=["athlete_id", "game_id"],
                how="left")  # fmt: skip
    x["pos"] = x.athlete_id.map(position)
    prior_games = actual.sort_values("day")[["athlete_id", "game_id", "min"]].copy()
    prior_games["before"] = prior_games.groupby("athlete_id")["min"].transform(
        lambda m: m.expanding().mean().shift()
    )
    x = x.merge(prior_games.drop(columns="min"), on=["athlete_id", "game_id"], how="left")

    # Regulars listed out before tip-off, judged only on games before that day.
    outs = []
    by_player = {k: g.sort_values("day") for k, g in actual.groupby("athlete_id")}
    for r in x[x.status.isin(SITTING) & (x.played == 0)].itertuples():
        g = by_player.get(r.athlete_id)
        if g is None:
            continue
        g = g[g.day < r.day]
        if len(g) >= 8 and g["min"].mean() >= 24:
            outs.append((r.game_id, r.team, r.athlete_id, r.pos, (r.day - g.day.max()).days))
    outs = pd.DataFrame(outs, columns=["game_id", "team", "a", "a_pos", "days_since"])
    print(f"{len(outs)} regular absences known before tip-off, {outs.a.nunique()} players")

    score(x, outs, effect, metrics, rng)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
