"""Offline spike, parts 1 to 3 (README.md here). Not app code: nothing imports it.

    cd docs/spikes/player-relationships
    uv run --with pandas --with pyarrow python experiment.py DATA_DIR

DATA_DIR holds player_box_2024.parquet to player_box_2027.parquet, from
https://github.com/sportsdataverse/sportsdataverse-data (release espn_nba_player_boxscores).
"""
# ruff: noqa: S101, T201

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from fantasy_helper.adapters.espn.mapper import map_rules as espn_rules
from fantasy_helper.adapters.sleeper.mapper import map_rules as sleeper_rules
from fantasy_helper.domain.stats import Stat
from fantasy_helper.engine.scoring import game_points

FIXTURES = Path(__file__).parents[3] / "tests/fixtures/recorded"
COLUMNS = {
    Stat.POINTS: "points", Stat.REBOUNDS: "rebounds", Stat.ASSISTS: "assists",
    Stat.STEALS: "steals", Stat.BLOCKS: "blocks", Stat.TURNOVERS: "turnovers",
    Stat.THREES_MADE: "three_point_field_goals_made",
    Stat.FIELD_GOALS_MADE: "field_goals_made", Stat.FIELD_GOALS_ATTEMPTED: "field_goals_attempted",
    Stat.FREE_THROWS_MADE: "free_throws_made", Stat.FREE_THROWS_ATTEMPTED: "free_throws_attempted",
}  # fmt: skip
GROUP = {"PG": "G", "SG": "G", "SF": "F", "PF": "F"}
REGULAR_MINUTES, REGULAR_GAMES = 24, 15
BOOTSTRAPS = 1000


def leagues():
    def read(name):
        return json.loads((FIXTURES / name).read_text())

    return {
        "espn": espn_rules(read("espn_points/settings.json")).rules.scoring,
        "sleeper": sleeper_rules(read("sleeper_points/league.json")).rules.scoring,
    }


def load(folder, season, rules):
    d = pd.read_parquet(Path(folder) / f"player_box_{season}.parquet")
    d = d[(d.season_type == 2) & (d.team_id.astype(int) <= 30)].copy()
    d["min"] = pd.to_numeric(d.minutes, errors="coerce").fillna(0.0)
    d = d[d["min"] > 0]
    for column in COLUMNS.values():
        d[column] = pd.to_numeric(d[column], errors="coerce").fillna(0.0)
    d["pos"] = d.athlete_position_abbreviation.map(lambda p: GROUP.get(p, p))
    for name, scoring in rules.items():
        assert set(scoring.weights) <= set(COLUMNS), "a weighted stat is missing from the file"
        d[name] = [
            game_points(dict(zip(COLUMNS, row, strict=True)), scoring)
            for row in d[list(COLUMNS.values())].itertuples(index=False, name=None)
        ]
    d["day"] = pd.to_datetime(d.game_date)
    return d


def pair_effects(d, metrics, *, min_out, strict, regular_games=REGULAR_GAMES):
    """One row per (absent regular, teammate): with/without differences for each metric."""
    rows = []
    for team, g in d.groupby("team_id"):
        order = g.drop_duplicates("game_id").sort_values(["day", "game_id"]).game_id
        index = {game: i for i, game in enumerate(order)}
        n = len(index)
        players = {}
        for pid, h in g.groupby("athlete_id"):
            m = np.full((len(metrics), n), np.nan)
            ix = [index[x] for x in h.game_id]
            m[:, ix] = h[metrics].to_numpy(float).T
            players[pid] = (m, h.pos.iloc[0], min(ix), max(ix))
        missing = {}
        for pid, (m, _, first, last) in players.items():
            played = ~np.isnan(m[0])
            if played.sum() >= regular_games and np.nanmean(m[0]) >= REGULAR_MINUTES:
                window = np.zeros(n, bool)
                window[first : last + 1] = True
                missing[pid] = window & ~played
        total = np.sum(list(missing.values()), axis=0) if missing else np.zeros(n)
        for a, out in missing.items():
            use = out.copy()
            if strict:
                before = np.r_[False, out[:-1]]
                after = np.r_[out[1:], False]
                use &= (before | after) & (total <= 2)
            m_a = players[a][0]
            present = ~np.isnan(m_a[0])
            for b, (m, pos, _, _) in players.items():
                if a == b:
                    continue
                played = ~np.isnan(m[0])
                x, z = m[:, use & played], m[:, present & played]
                if x.shape[1] < min_out or z.shape[1] < 10 or z[0].mean() < 12:
                    continue
                row = {
                    "team": team, "a": a, "b": b, "same": pos == players[a][1],
                    "n_out": x.shape[1], "n_in": z.shape[1],
                }  # fmt: skip
                for i, metric in enumerate(metrics):
                    row[metric] = x[i].mean() - z[i].mean()
                    row["se_" + metric] = np.sqrt(
                        x[i].var(ddof=1) / x.shape[1] + z[i].var(ddof=1) / z.shape[1]
                    )
                rows.append(row)
    return pd.DataFrame(rows)


def prior(train, metric):
    """Per same/different position: the average effect and the spread left after noise (t²)."""
    out = {}
    for same, g in train.groupby("same"):
        w = 1 / (g["se_" + metric] ** 2 + g[metric].var())
        mean = float((w * g[metric]).sum() / w.sum())
        t2 = max(0.0, float(((g[metric] - mean) ** 2 - g["se_" + metric] ** 2).mean()))
        out[bool(same)] = (mean, t2)
    return out


def interval(frame, better, worse, cluster, rng):
    """Mean improvement in absolute error (worse - better) and its 95% cluster interval."""
    gain = (frame[worse] - frame[better]).groupby(frame[cluster]).agg(["sum", "count"]).to_numpy()
    draws = rng.integers(0, len(gain), (BOOTSTRAPS, len(gain)))
    sums = gain[draws].sum(axis=1)
    low, high = np.percentile(sums[:, 0] / sums[:, 1], [2.5, 97.5])
    return f"{gain[:, 0].sum() / gain[:, 1].sum():+.3f} [{low:+.3f}, {high:+.3f}]"


def carry_over(label, train, test, metrics, rng):
    m = train.merge(test, on=["team", "a", "b"], suffixes=("", "_next"))
    print(f"\n{label}: {len(m)} pairs, {m.a.nunique()} absent regulars")
    if m.a.nunique() < 10:
        print("  too few")
        return
    for metric in metrics:
        p = prior(train, metric)
        mean = m.same.map(lambda s, p=p: p[bool(s)][0])
        t2 = m.same.map(lambda s, p=p: p[bool(s)][1])
        weight = t2 / (t2 + m["se_" + metric] ** 2)
        truth, raw = m[metric + "_next"], m[metric]
        e = pd.DataFrame({
            "a": m.a, "none": truth.abs(), "raw": (truth - raw).abs(),
            "average": (truth - mean).abs(),
            "blend": (truth - (mean + weight * (raw - mean))).abs(),
        })  # fmt: skip
        errors = "  ".join(f"{k} {e[k].mean():.2f}" for k in ("none", "raw", "average", "blend"))
        print(f"  {metric:8} r={raw.corr(truth):+.2f}  {errors}  mean weight {weight.mean():.2f}")
        print(
            f"           average over none {interval(e, 'average', 'none', 'a', rng)}"
            f" | blend over average {interval(e, 'blend', 'average', 'a', rng)}"
            f" | raw over none {interval(e, 'raw', 'none', 'a', rng)}"
        )


def halves(d):
    days = np.sort(d.day.unique())
    cut = days[len(days) // 2]
    return d[d.day < cut], d[d.day >= cut]


def shrink(frame, keys, value):
    """Group means pulled toward 0 by t² / (t² + se²)."""
    g = frame.groupby(keys)[value].agg(["mean", "var", "count"])
    se2 = g["var"] / g["count"]
    t2 = max(0.0, float((g["mean"] ** 2 - se2).mean()))
    return g["mean"] * t2 / (t2 + se2)


def defense(label, d, metric, rng):
    """Half to half: does the opponent, then the opponent's position split, reduce the error?"""
    first, second = halves(d)
    base = first.groupby("athlete_id")[metric].agg(["mean", "count"])
    base = base[base["count"] >= 10]["mean"]
    parts = []
    for part in (first, second):
        p = part[part.athlete_id.isin(base.index) & (part["min"] >= 12)].copy()
        p["left"] = p[metric] - p.athlete_id.map(base)
        parts.append(p)
    a, b = parts
    a["left"] -= a.left.mean()
    team = shrink(a, ["opponent_team_id"], "left")
    a["left2"] = a.left - a.opponent_team_id.map(team)
    split = shrink(a, ["opponent_team_id", "pos"], "left2")
    t = b.opponent_team_id.map(team)
    s = pd.Series(
        [split.get(k, 0.0) for k in zip(b.opponent_team_id, b.pos, strict=True)], index=b.index
    )
    centered = b.left - b.left.mean()
    e = pd.DataFrame({
        "opponent": b.opponent_team_id, "none": centered.abs(), "team": (centered - t).abs(),
        "position": (centered - t - s).abs(),
    })  # fmt: skip
    over_none = interval(e, "team", "none", "opponent", rng)
    print(
        f"{label} {metric:8} n={len(b)} none {e.none.mean():.3f} team {e.team.mean():.3f} "
        f"position {e.position.mean():.3f} | team over none {over_none}"
        f" | position over team {interval(e, 'position', 'team', 'opponent', rng)}"
        f" | sd of effects: team {team.std():.2f}, position {split.std():.2f}"
    )


def main(folder):
    rng = np.random.default_rng(20261222)
    rules = leagues()
    points = list(rules)
    metrics = ["min", *points]
    data = {season: load(folder, season, rules) for season in (2024, 2025, 2026, 2027)}
    for strict in (True, False):
        print(f"\n===== {'MAIN: filtered absences' if strict else 'CHECK: every absence'} =====")
        effects = {
            s: pair_effects(d, metrics, min_out=3 if s == 2027 else 5, strict=strict)
            for s, d in data.items()
        }
        for s, e in effects.items():
            means = "  ".join(
                f"{m} {e[e.same][m].mean():+.2f}/{e[~e.same][m].mean():+.2f}" for m in metrics
            )
            print(f"{s}: {len(e)} pairs, {e.a.nunique()} regulars; same/other position: {means}")
        for s in (2024, 2025, 2026):
            carry_over(f"{s} -> {s + 1}", effects[s], effects[s + 1], metrics, rng)
        for s in (2024, 2025, 2026):
            one, two = halves(data[s])
            carry_over(
                f"{s} first half -> second half",
                pair_effects(one, metrics, min_out=3, strict=strict),
                pair_effects(two, metrics, min_out=3, strict=strict),
                metrics, rng,
            )  # fmt: skip
    print("\n===== DEFENSE, first half -> second half =====")
    for s in data:
        for metric in points:
            defense(str(s), data[s], metric, rng)


if __name__ == "__main__":
    main(sys.argv[1])
