"""Made-up points leagues for `demo.py`: what the new look's points screen draws (ADR 0054).

Two reports, dated today: `full` is a busy mid-week morning with Claude's words, a warning, and a
card the new screen has no place for; `quiet` is the first morning of a matchup, with no points
yet, no games last night, no moves and no Claude. `held_report` is a league whose calls
are on hold. Every player and number is invented.
"""
# ruff: noqa: S101

from datetime import date, timedelta
from itertools import accumulate
from uuid import NAMESPACE_URL, UUID, uuid5

from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.facts import FactAdds, FactMatchup
from fantasy_helper.domain.holds import Hold, held_line
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, ReportKind
from fantasy_helper.domain.screens import (
    AgentPick,
    DayGames,
    DayStatus,
    GamesLeft,
    LastNight,
    LeagueScreen,
    LiveChange,
    LiveKind,
    LiveUpdate,
    Mark,
    MoveSource,
    PickedPlayer,
    PickWhy,
    PlayerNight,
    PointRange,
    RosterDay,
    RosterPlayer,
    ScreenMode,
    ScreenMove,
    ScreenPlayer,
    SeasonMove,
    SeasonView,
)
from fantasy_helper.domain.totals import RunningTotals, TeamTotals, TotalsPoint
from fantasy_helper.engine.recap import USUAL_SPREADS
from fantasy_helper.engine.win_probability import likely_range
from fantasy_helper.reports.held import held_card

RIVALS = "Rim Protectors United"
SUMMARY = "You lead by 27 and it is close from here. Beaumont for Keller is the move that matters."
RECAP = (
    "Your starters beat theirs by 98 on a night when Cunningsworth and Clayborn both went well "
    "past their usual range. Hartley's 5 for 17 is the only worry, and one bad night is no trend."
)


def pid(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"demo-player:{name}")


def player(name: str) -> ScreenPlayer:
    return ScreenPlayer(player_id=pid(name), name=name)


def night(name: str, value: float | None, usual: tuple[float, float] | None, *,
          slot: str = "UTIL", owner: str = "You", line: str = "", added_by: str | None = None,
          added_on: date | None = None, expected: bool = True) -> PlayerNight:  # fmt: skip
    """`usual` is (his typical game, one spread); `line` is "pts reb ast fgm fga". `expected` is
    False for a player nobody expected to play, who did anyway."""
    mark = None
    if usual is not None and value is not None:
        gap = (value - usual[0]) / usual[1]
        above, below = gap >= USUAL_SPREADS, gap <= -USUAL_SPREADS
        mark = Mark.ABOVE if above else Mark.BELOW if below else Mark.NORMAL
    keys = ("pts", "reb", "ast", "fgm", "fga")
    return PlayerNight(
        player_id=pid(name), name=name, nba_team="DEN", owner=owner, slot=slot,
        started=slot != "BENCH", value=value, expected=usual[0] if usual and expected else None,
        usual=None if usual is None else usual[0],
        low=None if usual is None else round(usual[0] - USUAL_SPREADS * usual[1], 2),
        high=None if usual is None else round(usual[0] + USUAL_SPREADS * usual[1], 2),
        mark=mark, line=dict(zip(keys, map(float, line.split()), strict=False)),
        added_by=added_by, added_on=added_on,
    )  # fmt: skip


def totals(start: date, banked: tuple[list[float], list[float]],
           ahead: tuple[list[float], list[float]]) -> RunningTotals:  # fmt: skip
    """Each team's points per day: the days played, then the days projected."""

    def line(name: str, mine: bool, played: list[float], coming: list[float]) -> TeamTotals:
        running = [0.0, *accumulate([*played, *coming])]
        done = len(played)
        return TeamTotals(name=name, mine=mine, points=tuple(
            TotalsPoint(
                day=start + timedelta(days=i - 1),
                actual=round(total, 1) if i <= done else None,
                projected=round(total, 1) if i >= done else None,
            )
            for i, total in enumerate(running)
        ))  # fmt: skip

    return RunningTotals(
        teams=(line("My Team", True, banked[0], ahead[0]), line(RIVALS, False, banked[1], ahead[1]))
    )


def games(start: date, rows: list[tuple[int, int, int]]) -> GamesLeft:
    """Each row is one day: (mine, stuck on my bench, theirs)."""
    return GamesLeft(
        slots=10,
        days=tuple(
            DayGames(day=start + timedelta(days=i), mine=m, my_bench=b, theirs=t, their_bench=0)
            for i, (m, b, t) in enumerate(rows)
        ),
        mine=sum(r[0] for r in rows),
        theirs=sum(r[2] for r in rows),
    )


def rostered(name: str, slot: str, days: dict[date, DayStatus], over: float) -> RosterPlayer:
    return RosterPlayer(
        player_id=pid(name), name=name, nba_team="DEN", slot=slot, over_replacement=over,
        days=tuple(RosterDay(day=d, status=s) for d, s in sorted(days.items())),
    )  # fmt: skip


def agent_pick(today: date, *, points: bool) -> AgentPick:
    """Claude's own add: not the numbers' player in points, the same one in categories."""
    hunch = PickedPlayer(player_id=pid("Colton Murray-Bowles"), name="Colton Murray-Bowles",
                         projected=88.4 if points else 6.1, games=3)  # fmt: skip
    numbers = PickedPlayer(player_id=pid("Peyton Pritchett"), name="Peyton Pritchett",
                           projected=97.2, games=4)  # fmt: skip
    return AgentPick(
        recommendation_id=pid(f"agent {points}"), pick=hunch,
        numbers=numbers if points else hunch, points=points, day=today,
        last=today + timedelta(days=6), confidence="medium",
        reasons=(
            PickWhy(text="Barnaby is out, and Murray-Bowles took most of those minutes.", facts=(
                "Teammate Scott Barnaby: out (Finger), averages 35 minutes, team games missed in "
                "a row: 3.",
                "Last 4 team games, newest first (fantasy points): 66.0 in 37 min, 63.0 in 36 min, "
                "21.0 in 24 min, did not play.")),
            PickWhy(text="The coach says the job stays Murray-Bowles's until Barnaby is back.",
                    facts=("News, Dec 21: Murray-Bowles will keep starting. The coach said so "
                           "after Sunday's win, and gave no date for Barnaby's return.",)),
        ),
        against=PickWhy(text="Two big games is a short run, and there is one game fewer than "
                        "Pritchett has.", facts=(
                            f"Projected {'fantasy points' if points else 'category score'}: "
                            f"{hunch.projected}, games: 3.",)),
        offered=12, considered=141, hurt=31, no_games=2, unmatched=1,
    )  # fmt: skip


def season_view(*, points: bool) -> SeasonView:
    """Two adds for the rest of the season: with points, or (a categories league) with names."""
    adds = (
        ("Colton Murray-Bowles", "Corey Keller", 4.3, 0.71, (28.6, 20.0, 25.1, 21.7),
         (21.0, 63.0, 66.0), ("REB", "BLK", "FG%", "STL"), ("3PM",)),
        ("Shay Gilcrest-Alexandrov", "Ayo Dosanto", 1.6, 0.58, (24.4, 21.2, 23.0, 20.4),
         (30.5, 18.0, 33.0), ("AST",), ()),
    )  # fmt: skip
    return SeasonView(
        moves=tuple(
            SeasonMove(
                recommendation_id=pid(f"season {add} {points}"), add=player(add),
                drop=player(drop), gain=gain, ahead=ahead,
                add_value=worth[0] if points else None, drop_value=worth[1] if points else None,
                add_average=worth[2] if points else None,
                drop_average=worth[3] if points else None,
                add_last=last if points else (), helps=() if points else helps,
                costs=() if points else costs,
            )
            for add, drop, gain, ahead, worth, last, helps, costs in adds
        ),
        judged=214, hurt=31, few_games=40, idle=58,
    )  # fmt: skip


def full_screen(today: date) -> LeagueScreen:
    d = [today + timedelta(days=i) for i in range(4)]
    last = today - timedelta(days=1)
    starts, bench, out = DayStatus.STARTS, DayStatus.BENCH, DayStatus.OUT
    mine = (
        night("Cass Cunningsworth", 48.0, (36.8, 8.5), slot="PG", line="29 6 9 11 19"),
        night("Alp Sengurian", 44.0, (35.4, 9.0), slot="C", line="24 12 4 10 16"),
        night("Tyrell Maxwell", 41.0, (38.2, 9.5), slot="SG", line="27 3 6 9 20"),
        night("Scott Barnaby", 37.5, (36.0, 8.2), slot="SF", line="18 9 6 7 15"),
        night("Nico Clayborn", 37.5, (24.6, 6.9), slot="C", line="16 13 2 7 9"),
        night("Pasqual Siakamoto", 33.0, (31.4, 7.4), slot="PF", line="20 7 3 8 14"),
        night("Tyler Hartley", 16.0, (30.1, 8.0), slot="G", line="12 3 2 5 17"),
        night(
            "Joey Embleton", 27.0, (39.5, 10.0), slot="BENCH", line="17 6 2 6 15", expected=False
        ),
        night("Evan Mobleyson", None, (33.0, 8.0), slot="PF"),
        night("Jabari Smithson Jr.", 33.0, (23.0, 7.5), slot="BENCH", line="21 8 1 8 13"),
    )
    theirs = (
        night("Donovan Mitchum", 45.5, (39.0, 9.0), owner=RIVALS, line="31 4 6 11 22"),
        night("Brandon Millerton", 36.0, (30.0, 8.8), owner=RIVALS, line="24 5 3 9 18"),
        night("Jalen Willingham", 36.0, (33.1, 7.8), owner=RIVALS, line="21 6 5 8 17"),
        night("Jaylen Brownfield", 22.0, (34.5, 8.5), owner=RIVALS, line="13 5 2 5 16"),
        night("Darius Garlander", 19.5, (29.0, 8.0), owner=RIVALS, line="11 2 6 4 13"),
    )
    top = (
        night(
            "Nikola Jokanović", 71.0, (58.0, 12.0), owner="Glass Cleaners", line="34 16 13 13 21"
        ),
        night("Vic Wembley", 64.0, (52.0, 13.0), owner="Buzzer Beaters", line="31 12 4 11 20"),
        night("Luka Dončević", 59.0, (55.0, 12.0), owner="Glass Cleaners", line="38 7 9 12 25"),
    )
    bank = ([214.0, 117.0, 257.0], [187.0, 215.0, 159.0])
    ahead = ([262.4, 318.0, 226.1, 287.7], [264.2, 299.1, 295.0, 231.8])
    line = totals(d[0] - timedelta(days=3), bank, ahead)
    ends = [t.points[-1].projected for t in line.teams]
    assert ends[0] is not None
    assert ends[1] is not None
    return LeagueScreen(
        mode=ScreenMode.POINTS, week=9, week_start=d[0] - timedelta(days=3), week_end=d[3],
        opponent=RIVALS,
        matchup=FactMatchup(opponent=RIVALS, my_points=ends[0], my_sd=62.0, their_points=ends[1],
                            their_sd=60.0, my_banked=sum(bank[0]), their_banked=sum(bank[1]),
                            win_probability=0.64),
        # Two changes since the morning, one of them on nobody's team in this matchup (ADR 0073).
        live=LiveUpdate(at=utc_now(), changes=(
            LiveChange(**dict(player("Darius Garlander")), kind=LiveKind.OUT, mine=False,
                       at=utc_now()),
            LiveChange(**dict(player("Vic Wembley")), kind=LiveKind.ADDED, at=utc_now()),
        )),
        totals=line,
        games_left=games(d[0], [(8, 0, 8), (10, 2, 9), (7, 0, 9), (9, 0, 7)]),
        adds=FactAdds(allowed=4, left=3),
        moves=(
            ScreenMove(source=MoveSource.CLAUDE, recommendation_id=pid("move 1"),
                       add=player("Tremont Beaumont"), drop=player("Corey Keller"), gain=18.4,
                       games_added=2, add_days=(d[0], d[2], d[3]), confidence="high",
                       why="Beaumont plays three more times, and you have an open slot all three "
                           "days. Keller has one game left.",
                       against="His minutes dip when the rotation is healthy."),
            ScreenMove(source=MoveSource.CLAUDE, recommendation_id=pid("move 2"),
                       add=player("Shay Gilcrest-Alexandrov"), drop=player("Ayo Dosanto"), gain=9.7,
                       games_added=1, add_days=(d[2],), confidence="medium",
                       why="Gilcrest-Alexandrov fills your empty center slot.",
                       against="It leaves one add for the weekend."),
            ScreenMove(source=MoveSource.ENGINE, recommendation_id=pid("move 3"),
                       add=player("Peyton Pritchett"), drop=player("Jabari Smithson Jr."),
                       gain=4.1, games_added=1, add_days=(d[1], d[3]), ahead=0.58),
        ),
        season=season_view(points=True), agent=agent_pick(today, points=True),
        night=LastNight(
            day=last, games=9, opponent=RIVALS, lineups_known=True, my_points=257.0,
            their_points=159.0, mine=mine, theirs=theirs, top=top,
            pickups=(
                night("Keyon Georgeson", 46.0, (30.7, 9.0), owner="Glass Cleaners",
                      line="28 4 7 10 18", added_by="Glass Cleaners",
                      added_on=last - timedelta(days=2)),
            ),
            better=(night("Dyson Danville", 49.0, (31.2, 9.0), owner="Buzzer Beaters",
                          line="19 8 8 8 14"),),
            worse=(night("Jamal Morantz", 14.0, (36.5, 10.0), owner="Glass Cleaners",
                         line="9 2 4 3 15"),),
            sat_out=(night("Jaren Jaxson Jr.", None, (34.0, 9.0), owner="Buzzer Beaters"),),
        ),
        roster=(
            rostered("Tyrell Maxwell", "SG", {d[1]: starts, d[3]: starts}, 14.0),
            rostered("Cass Cunningsworth", "PG", {d[0]: starts, d[2]: starts}, 13.1),
            rostered("Scott Barnaby", "SF", {d[1]: starts}, 11.2),
            rostered("Alp Sengurian", "C", {d[0]: starts, d[3]: starts}, 10.4),
            rostered("Pasqual Siakamoto", "PF", {d[2]: starts}, 7.9),
            rostered("Tyler Hartley", "G", {d[1]: starts, d[3]: starts}, 5.5),
            rostered("Nico Clayborn", "C", {d[1]: bench, d[3]: starts}, 2.0),
            rostered("Evan Mobleyson", "PF", {d[0]: out, d[2]: out}, 9.6),
            rostered("Devonte Bookman", "UTIL", {d[0]: starts, d[3]: starts}, 12.6),
            rostered("Jabari Smithson Jr.", "BENCH", {d[1]: bench}, 0.4),
            rostered("Joey Embleton", "BENCH", {d[1]: bench}, 8.1),
            rostered("Corey Keller", "BENCH", {d[1]: starts}, -4.2),
            rostered("Ayo Dosanto", "BENCH", {}, -2.8),
        ),
        listed={
            **dict.fromkeys(map(pid, ("Shay Gilcrest-Alexandrov", "Jabari Smithson Jr.",
                                      "Devonte Bookman", "Brandon Millerton")),
                            InjuryStatus.DAY_TO_DAY),
            **dict.fromkeys(map(pid, ("Donovan Mitchum", "Evan Mobleyson",
                                      "Tyler Hartley", "Corey Keller")), InjuryStatus.OUT),
        },
        warnings=("Our totals don't match ESPN's, so treat them with care.",),
        summary=SUMMARY, recap=RECAP,
    )  # fmt: skip


def ending(points: float, sd: float) -> PointRange:
    low, high = likely_range(points, sd)
    return PointRange(low=round(low, 1), high=round(high, 1))


def quiet_screen(today: date) -> LeagueScreen:
    ahead = ([210.0, 251.0, 198.0, 240.0, 230.0, 205.0, 214.0],
             [220.0, 239.0, 205.0, 251.0, 244.0, 215.0, 226.0])  # fmt: skip
    line = totals(today, ([], []), ahead)
    return LeagueScreen(
        mode=ScreenMode.POINTS, week=10, week_start=today, week_end=today + timedelta(days=6),
        opponent=RIVALS,
        matchup=FactMatchup(opponent=RIVALS, my_points=1548.0, my_sd=80.0, their_points=1600.0,
                            their_sd=82.0, my_banked=0.0, their_banked=0.0, win_probability=0.33),
        my_range=ending(1548.0, 80.0), their_range=ending(1600.0, 82.0),
        totals=line,
        games_left=games(today, [(6, 0, 7), (8, 0, 8), (6, 0, 6), (9, 0, 9), (8, 0, 8), (6, 0, 7),
                                 (7, 0, 7)]),
        adds=FactAdds(allowed=4, left=4),
        season=SeasonView(judged=211, hurt=29, few_games=44, idle=60),
        night=LastNight(day=today - timedelta(days=1), games=0),
        roster=(rostered("Devonte Bookman", "UTIL", {today: DayStatus.STARTS}, 12.6),),
    )  # fmt: skip


def points_reports(user_id: UUID, today: date, full: UUID, quiet: UUID) -> list[ReportDocument]:
    """One report each for the two leagues, with the cards today's app shows for them."""
    busy, calm = full_screen(today), quiet_screen(today)
    cards = [
        Card(id="ai-summary", kind=CardKind.RECAP, title="Claude's take", body=SUMMARY),
        *(
            Card(id=f"ai-move-{i}", kind=CardKind.MOVE, recommendation_id=m.recommendation_id,
                 title=f"Add {m.add.name}, drop {m.drop.name}", body=m.why or "",
                 items=(f"+{m.gain:.1f} expected points this week",),
                 data={"add": str(m.add.player_id), "add_name": m.add.name,
                       "drop": str(m.drop.player_id), "drop_name": m.drop.name})
            for i, m in enumerate(busy.moves)
        ),
        Card(id="ai-recap", kind=CardKind.RECAP, title="Claude on last night", body=RECAP),
        Card(id="daily-mismatch", kind=CardKind.MATCHUP,
             title="Our numbers differ from ESPN's for last night",
             body="1 of the 4 totals we compare with ESPN's own don't agree.",
             items=("Last night (you): ours 257.0, ESPN 259.5",)),
        Card(id="made-up-news", kind=CardKind.NEWS, title="A kind of card added later",
             body="The new screen has no place for this one, so it shows under More."),
    ]  # fmt: skip
    empty = Card(id="daily-no-games", kind=CardKind.RECAP, title="No NBA games last night",
                 body="There were no games last night, so there is nothing to recap.")  # fmt: skip
    return [
        ReportDocument(user_id=user_id, league_id=league, kind=ReportKind.DAILY, for_date=today,
                       generated_at=utc_now(), cards=tuple(made), screen=screen)
        for league, made, screen in ((full, cards, busy), (quiet, [empty], calm))
    ]  # fmt: skip


def held_report(user_id: UUID, today: date, league_id: UUID) -> ReportDocument:
    """A league whose calls are on hold (ADR 0057): the reason first, then the recap."""
    held = (Hold.PLAYERS_UNMATCHED, Hold.PROJECTIONS_MISSING)
    screen = full_screen(today).model_copy(update={
        "moves": (), "matchup": None, "totals": None, "odds_call_id": None, "summary": None,
        "recap": None, "season": None, "agent": None, "warnings": (held_line(held),),
    })  # fmt: skip
    recap = Card(id="recap", kind=CardKind.RECAP, title="Last night", body="A made-up recap.")
    return ReportDocument(user_id=user_id, league_id=league_id, kind=ReportKind.DAILY,
                          for_date=today, generated_at=utc_now(),
                          cards=(held_card(held), recap), screen=screen,
                          engine_only=True)  # fmt: skip
