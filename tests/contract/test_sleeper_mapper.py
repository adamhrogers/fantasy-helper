from collections import Counter

from fantasy_helper.adapters.sleeper import mapper
from fantasy_helper.domain.league import LineupMode, ScoringBonus
from fantasy_helper.domain.player import NBA_TEAMS, IdSource
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.records import TransactionKind
from fantasy_helper.domain.stats import Stat
from tests.contract.conftest import recorded

LEAGUE = "sleeper_points"


def test_rules_bonuses_and_lock_in() -> None:
    record = mapper.map_rules(recorded(f"{LEAGUE}/league.json"))
    rules = record.rules
    assert record.unmapped_scoring == ()
    assert rules.scoring.weights == {
        Stat.POINTS: 1, Stat.REBOUNDS: 1, Stat.ASSISTS: 2, Stat.STEALS: 3, Stat.BLOCKS: 3,
        Stat.TURNOVERS: -2, Stat.FIELD_GOALS_MADE: 1, Stat.FIELD_GOALS_ATTEMPTED: -0.5,
        Stat.FREE_THROWS_MADE: 1, Stat.FREE_THROWS_ATTEMPTED: -1, Stat.THREES_MADE: 0.5,
    }  # fmt: skip
    assert set(rules.scoring.bonuses) == {
        ScoringBonus(stat=Stat.POINTS, threshold=40, points=2),
        ScoringBonus(stat=Stat.POINTS, threshold=50, points=2),
    }
    assert rules.lineup_mode is LineupMode.LOCK_IN  # Adam confirmed the league is lock-in
    assert rules.team_count == 10
    assert {s.slot: s.count for s in rules.roster_slots} == {
        "PG": 1, "SG": 1, "SF": 1, "PF": 1, "C": 1, "G": 1, "F": 1,
        "UTIL": 3, "BENCH": 3, "IR": 2,
    }  # fmt: skip


def test_other_leagues_scoring_maps_onto_the_same_box_score() -> None:
    """Keys this league leaves at 0 but others might use: missed shots fold into attempts and
    makes, fouls are box score stats, and anything without a box score stat is reported."""
    league = recorded(f"{LEAGUE}/league.json")
    league["scoring_settings"] |= {
        "fgmi": -1.0, "tpmi": -0.5, "tf": -2.0, "bonus_reb_20p": 1.5, "plus_minus": 0.5,
    }  # fmt: skip
    record = mapper.map_rules(league)
    weights = record.rules.scoring.weights
    assert weights[Stat.FIELD_GOALS_ATTEMPTED] == -1.5  # -0.5 (fga) - 1 (fgmi)
    assert weights[Stat.FIELD_GOALS_MADE] == 2.0  # +1 (fgm) + 1 (fgmi)
    assert weights[Stat.THREES_ATTEMPTED] == -0.5  # tpa is 0 here; tpmi -0.5
    assert weights[Stat.THREES_MADE] == 1.0  # +0.5 (tpm) + 0.5 (tpmi)
    assert weights[Stat.TECHNICAL_FOULS] == -2.0
    assert (
        ScoringBonus(stat=Stat.REBOUNDS, threshold=20, points=1.5) in record.rules.scoring.bonuses
    )
    assert record.unmapped_scoring == ("plus_minus (+0.5)",)


def test_standings_are_saved_only_when_its_clear_which_weeks_they_cover() -> None:
    league = recorded(f"{LEAGUE}/league.json")  # weeks 1 and 2 scored
    rosters = recorded(f"{LEAGUE}/rosters.json")
    records = {r.team_external_id: r for r in mapper.map_standings(league, rosters)}
    assert len(records) == 10
    assert {r.week for r in records.values()} == {2}
    assert (records["1"].points_for, records["1"].points_against) == (806.0, 827.5)
    assert sum(r.points_for for r in records.values()) == sum(
        r.points_against for r in records.values()
    )
    # With 9 teams, one has a bye each week: 8 results a week, 16 by now.
    nine = [{**r, "settings": {**r["settings"], "wins": 2, "losses": 0}} for r in rosters[:9]]
    nine[0]["settings"]["wins"] = nine[1]["settings"]["wins"] = 1
    assert len(mapper.map_standings(league, nine)) == 9
    # Sleeper scored week 3 between the two answers: the totals aren't week 2's.
    for roster in rosters:
        roster["settings"]["wins"] += 1
    assert mapper.map_standings(league, rosters) == []
    # Playing the median too gives two results a week.
    for roster in rosters:
        roster["settings"] |= {"wins": 3, "losses": 1, "ties": 0}
    league["settings"]["league_average_match"] = 1
    assert len(mapper.map_standings(league, rosters)) == 10
    league["settings"]["last_scored_leg"] = 0  # before week 1 is scored
    assert mapper.map_standings(league, rosters) == []


def test_rosters_place_every_player_once() -> None:
    league = recorded(f"{LEAGUE}/league.json")
    rosters = recorded(f"{LEAGUE}/rosters.json")
    teams, entries = mapper.map_rosters(league, rosters, recorded(f"{LEAGUE}/users.json"))
    assert len(teams) == 10
    assert all(team.name.startswith("Team ") for team in teams)  # redacted fixture
    expected = sum(len(set(r.get("players") or []) - set(r.get("taxi") or [])) for r in rosters)
    assert len(entries) == expected
    per_team = Counter((e.team_external_id, e.player.external_id) for e in entries)
    assert max(per_team.values()) == 1
    assert all(e.player.source is IdSource.SLEEPER for e in entries)
    starting = sum(1 for p in league["roster_positions"] if p != "BN")
    for team in teams:
        starters = [
            e
            for e in entries
            if e.team_external_id == team.external_id and e.slot not in ("BENCH", "IR")
        ]
        assert len(starters) <= starting


def test_matchups_pair_up_each_week() -> None:
    for week in (1, 2, 3):
        matchups = mapper.map_matchups(week, recorded(f"{LEAGUE}/matchups_{week}.json"))
        assert len(matchups) == 5
        assert all(m.away is not None for m in matchups)
        assert all(m.period == week for m in matchups)
    week1 = mapper.map_matchups(1, recorded(f"{LEAGUE}/matchups_1.json"))
    assert any(m.home.player_points for m in week1)


def test_transactions() -> None:
    records = mapper.map_transactions(recorded(f"{LEAGUE}/transactions_3.json"))
    assert Counter(r.kind for r in records) == {
        TransactionKind.FREE_AGENT: 10,
        TransactionKind.WAIVER: 3,
        TransactionKind.COMMISSIONER: 1,
    }
    assert all(r.scoring_period == 3 for r in records)
    assert all(r.proposed_at is not None for r in records)


def test_players_use_standard_codes_and_skip_inactive() -> None:
    raw = recorded("sleeper_public/players.json")
    players = mapper.map_players(raw)
    active = sum(1 for p in raw.values() if p.get("active") and p.get("position") != "DEF")
    assert len(players) == active
    assert all(p.nba_team in NBA_TEAMS or p.nba_team is None for p in players)
    assert all(p.key.source is IdSource.SLEEPER for p in players)
    diabate = next(p for p in players if p.full_name == "Moussa Diabaté")
    assert diabate.nba_team == "CHA"
    assert diabate.birth_date is not None
    assert sum(1 for p in players if p.birth_date) >= len(players) * 0.95


def test_injuries_map_sleeper_codes() -> None:
    raw = recorded("sleeper_public/players.json")
    statuses = Counter(i.status for i in mapper.map_injuries(raw))
    codes = Counter(str(p.get("injury_status")) for p in raw.values() if p.get("active"))
    assert statuses[InjuryStatus.OUT] == codes["Out"]
    assert statuses[InjuryStatus.DAY_TO_DAY] == codes["GTD"] + codes["DTD"]


def test_weekly_projections_are_one_game_each() -> None:
    rows = recorded("sleeper_public/projections_week.json")
    projections = mapper.map_projections(rows, per_game_rows=True)
    assert len(projections) == len(rows)
    assert all(p.game_date is not None for p in projections)
    not_playing = sum(1 for r in rows if not r.get("stats"))
    assert not_playing == 64  # expected to sit (mostly injured) on 2026-11-06's snapshot
    assert sum(1 for p in projections if p.games == 0.0 and not p.per_game) == not_playing
    assert all(0 <= p.per_game.get(Stat.POINTS, 0) < 60 for p in projections)


def test_season_projections_are_per_game_averages() -> None:
    rows = [{"player_id": "1", "stats": {"gp": 1.0, "pts": 31.88, "reb": 7.71, "adp_std": 3.2}}]
    (projection,) = mapper.map_projections(rows, per_game_rows=False)
    assert projection.per_game == {Stat.POINTS: 31.88, Stat.REBOUNDS: 7.71}
    assert projection.games is None
    assert projection.game_date is None
