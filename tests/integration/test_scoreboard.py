"""The scoreboard from saved rows (ADR 0075), on Postgres: whose add each saved call is, what is
left out and counted, and takes against the number the take form showed."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.cli import report as report_cli
from fantasy_helper.cli import scoreboard_text
from fantasy_helper.domain.league import (
    CategoryRule,
    League,
    LeagueFormat,
    LeagueRules,
    LineupMode,
    Platform,
    RosterSlot,
    ScoringRules,
    ScoringType,
)
from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Producer,
    Recommendation,
    ai_key,
    season_add_key,
)
from fantasy_helper.domain.records import (
    ItemAction,
    MatchupRecord,
    MatchupSide,
    PlayerKey,
    RosterEntryRecord,
    RulesRecord,
    StandingsRecord,
    TransactionItem,
    TransactionKind,
    TransactionRecord,
    TransactionStatus,
)
from fantasy_helper.domain.stats import Stat
from fantasy_helper.domain.takes import Direction, Horizon, Take
from fantasy_helper.domain.users import Role, User
from fantasy_helper.evaluation import grader, scoreboard_data
from fantasy_helper.evaluation.metrics import Reason, Status
from fantasy_helper.evaluation.scoreboard import NoVerdict, Swap, Verdict, Whose, Why
from fantasy_helper.facts import player_numbers
from fantasy_helper.pipeline.lock_calls import ENGINE_PRODUCER
from fantasy_helper.storage.repositories import league_data, leagues, takes, users
from fantasy_helper.storage.repositories import recommendations as registry
from fantasy_helper.storage.tables import (
    PlayerExternalIdRow,
    ProjectionSnapshotRow,
    ProjectionValueRow,
)
from tests.integration.test_grades import _Clock, game, line, player, run, scratch

__all__ = ["scratch"]

pytestmark = pytest.mark.db

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
MORNING = datetime(2026, 11, 2, 11, 0, tzinfo=UTC)  # a Monday, 6 AM Eastern
POINTS = ScoringRules(scoring_type=ScoringType.POINTS, weights={Stat.POINTS: 1.0})
CATS = ScoringRules(
    scoring_type=ScoringType.CATEGORIES, categories=(CategoryRule(name="PTS", stat=Stat.POINTS),)
)
CARTER = Producer(agent_setup="carter", models=("m",), prompt_version="1", trace_id="t")
DAYS = [date(2026, 10, 21) + timedelta(days=2 * n) for n in range(14)]  # a game every other day


class World:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.owner = users.create(session, User(
            email="board@example.com", display_name="Board", timezone="America/New_York",
            role=Role.OWNER,
        )).id  # fmt: skip
        self.points = self.league("Points", Platform.ESPN, POINTS)
        self.cats = self.league("Cats", Platform.ESPN, CATS)
        self.games = [game(session, d, n + 1, n) for n, d in enumerate(DAYS)]
        game(session, date(2027, 4, 11), 170, 99)  # the season is still on
        session.flush()
        self.p = {n: player(session, n) for n in ("Add", "Drop", "Other", "Star")}
        session.flush()
        for name, pid in self.p.items():
            session.add(PlayerExternalIdRow(
                source="espn", external_id=name, player_id=pid, match_method="primary"
            ))  # fmt: skip
        # Points a game: Add 10 then 30 from Nov 2 on, Drop 12, Other 15, Star 40.
        for n, d in enumerate(DAYS):
            for name, pts in (("Add", 10.0 if d < MORNING.date() else 30.0), ("Drop", 12.0),
                              ("Other", 15.0), ("Star", 40.0)):  # fmt: skip
                line(session, self.p[name], self.games[n], d, n + 1, pts)
        snapshot = uuid4()
        session.add(ProjectionSnapshotRow(
            id=snapshot, provider="espn", scope="season", season=2027,
            pulled_at=datetime(2026, 10, 20, tzinfo=UTC), raw_key="p",
        ))  # fmt: skip
        session.flush()
        for name, pts in (("Drop", 9.0), ("Other", 14.0), ("Star", 38.0)):  # none for Add
            session.add(ProjectionValueRow(snapshot_id=snapshot, player_id=self.p[name], pts=pts))
        session.flush()

    def league(self, name: str, platform: Platform, scoring: ScoringRules) -> UUID:
        saved, _ = leagues.upsert(self.session, League(
            user_id=self.owner, platform=platform, external_id=name, season=2027, name=name,
            my_team_external_id="T1",
        ))  # fmt: skip
        rules = LeagueRules(
            team_count=2, lineup_mode=LineupMode.DAILY, scoring=scoring,
            roster_slots=(RosterSlot.named("UTIL", 2),),
        )  # fmt: skip
        league_data.save_rules(self.session, saved.id, RulesRecord(rules=rules), MORNING)
        return saved.id

    def call(self, key: str, claim: Swap, other: Swap, *, at: datetime = MORNING,
             producer: Producer = ENGINE_PRODUCER, league: UUID | None = None,
             kind: CallType = CallType.ADD_DROP) -> None:  # fmt: skip
        def moves(s: Swap) -> Claim:
            pairs = ((Action.ADD, s.added), (Action.DROP, s.dropped))
            return Claim(text="x", moves=tuple(Move(action=a, player_id=p) for a, p in pairs if p))

        tip = at + timedelta(hours=1)
        registry.record(self.session, Recommendation(
            created_at=at, league_id=league or self.points, user_id=self.owner,
            platform=Platform.ESPN, format=LeagueFormat.POINTS, call_type=kind,
            claim=moves(claim), expected_value=1.0, confidence=0.6, baseline_call=moves(other),
            inputs=CallInputs(projection_snapshot_ids=(), settings_version=1), producer=producer,
            outcome_window=OutcomeWindow(start=tip, end=tip + timedelta(days=7)),
            first_tip_utc=tip,
        ), key)  # fmt: skip

    def on_team(self, name: str) -> tuple[RosterEntryRecord, UUID]:
        key = PlayerKey(source=IdSource.ESPN, external_id=name)
        return RosterEntryRecord(team_external_id="T1", slot="UTIL", player=key), self.p[name]

    def pickup(self, n: str, added: list[str], dropped: list[str], at: datetime, *,
               waiver: bool = False, league: UUID | None = None,
               team: str = "T1") -> None:  # fmt: skip
        def items(names: list[str], action: ItemAction) -> list[TransactionItem]:
            return [
                TransactionItem(player=PlayerKey(source=IdSource.ESPN, external_id=x),
                                action=action) for x in names
            ]  # fmt: skip

        league_data.upsert_transactions(self.session, league or self.points, [TransactionRecord(
            external_id=n, kind=TransactionKind.WAIVER if waiver else TransactionKind.FREE_AGENT,
            status=TransactionStatus.EXECUTED, team_external_id=team, proposed_at=at,
            items=(*items(added, ItemAction.ADD), *items(dropped, ItemAction.DROP)),
        )])  # fmt: skip


def test_adds_go_to_their_side_and_everything_left_out_is_counted(
    scratch: tuple[str, Engine],
) -> None:
    _, engine = scratch
    with Session(engine) as session, session.begin():
        w = World(session)
        add, drop, other, star = (w.p[n] for n in ("Add", "Drop", "Other", "Star"))
        day = MORNING.date()
        # The numbers: the same swap twice, one in the categories league.
        w.call(season_add_key(day, add, drop), Swap(add, drop), Swap(other, drop))
        w.call(season_add_key(day + timedelta(days=1), add, drop), Swap(add, drop),
               Swap(other, drop), at=MORNING + timedelta(days=1))  # fmt: skip
        w.call(season_add_key(day, add, drop), Swap(add, drop), Swap(None, None), league=w.cats)
        # Carter: the add of the day, a first call in the chat to stand pat, then a changed mind.
        w.call(ai_key("picks", day, "add"), Swap(star, None), Swap(other, None), producer=CARTER)
        turn = uuid4()
        w.call(ai_key("chat", day, f"{turn}:first"), Swap(None, None), Swap(add, drop),
               producer=CARTER)  # fmt: skip
        w.call(ai_key("chat", day, f"{turn}:changed"), Swap(add, drop), Swap(add, drop),
               producer=CARTER)  # fmt: skip
        # On nobody's side.
        live = ENGINE_PRODUCER.model_copy(update={"agent_setup": "live"})
        w.call(f"live:{add}", Swap(add, drop), Swap(None, None), producer=live)
        kept = ai_key("baseline", day, season_add_key(day, add, drop))
        w.call(kept, Swap(add, drop), Swap(None, None), producer=CARTER)
        # Players merged since: the add can't be scored, or only its comparison can't.
        gone = uuid4()
        w.call(season_add_key(day, star, gone), Swap(star, gone), Swap(other, gone))
        w.call(season_add_key(day, star, drop), Swap(star, drop), Swap(gone, drop))
        # A streaming move is logged on Monday only, and followed on Thursday.
        w.call(f"stream:3:{star}:{other}", Swap(star, other), Swap(None, None),
               kind=CallType.STREAM)  # fmt: skip
        w.pickup("9", ["Star"], ["Other"], MORNING + timedelta(days=3))
        # Dropped and claimed back the same day: that morning's roster still had him.
        league_data.replace_roster(session, w.points, day - timedelta(days=1), [w.on_team("Other")])
        league_data.replace_roster(session, w.points, day, [w.on_team("Other")])
        # Mine: a free agent the app had named, a waiver that went through on Nov 4, and leftovers.
        after = MORNING + timedelta(hours=3)
        w.pickup("1", ["Add"], ["Drop"], after)
        w.pickup("2", ["Other"], ["Drop"], after, waiver=True)
        league_data.replace_roster(session, w.points, date(2026, 11, 4), [w.on_team("Other")])
        w.pickup("3", ["Star"], ["Drop"], after, waiver=True)  # never on a saved roster
        w.pickup("4", ["Star"], [], after)
        w.pickup("5", ["Star", "Other"], ["Drop"], after)
        w.pickup("6", ["Nobody"], ["Drop"], after)
        w.pickup("7", ["Add"], ["Drop"], after, league=w.cats)
        w.pickup("8", ["Add"], ["Drop"], after, team="T2")  # someone else's
        owner = w.owner
    with Session(engine) as session:
        board = scoreboard_data.load(session, owner, NOW)

    by = {(s.add.whose, s.add.swap.added): s for s in board.adds}
    assert len(by) == len(board.adds) == 8
    # Nov 2 to 8 has games on the 2nd, 4th, 6th and 8th.
    numbers = by[Whose.NUMBERS, add]
    assert (numbers.week.value, numbers.since.value) == (4 * 18, 18)
    assert numbers.other_week is not None
    assert numbers.other_week.value == 4 * 3
    daily = by[Whose.CARTER_DAILY, star]
    assert daily.week.value == 160
    assert daily.other_week is not None
    assert daily.other_week.value == 60
    pat = by[Whose.CARTER_CHAT, None]
    assert pat.week.value == 0
    assert pat.other_week is not None
    assert pat.other_week.value == 72
    assert by[Whose.CARTER_CHANGED, add].week.value == 72
    mine, waiver = by[Whose.YOU, add], by[Whose.YOU, other]
    assert (mine.week.value, mine.add.suggested) == (72, True)
    # From Nov 4: the 4th, 6th, 8th and 10th.
    assert (waiver.week.value, waiver.add.suggested) == (12, False)
    assert waiver.add.start == datetime(2026, 11, 4, 5, tzinfo=UTC)
    assert by[Whose.YOU, star].add.suggested
    assert by[Whose.NUMBERS, star].add.other is None
    assert board.left_out == {
        Whose.NUMBERS: {Why.REPEAT: 1, Why.CATEGORIES: 1, Why.UNKNOWN_PLAYER: 1,
                        Why.UNKNOWN_OTHER: 1},
        Whose.YOU: {Why.NO_TIME: 1, Why.NO_DROP: 1, Why.SEVERAL: 1, Why.UNKNOWN_PLAYER: 1,
                    Why.CATEGORIES: 1},
    }  # fmt: skip
    assert board.not_adds == {Why.LIVE: 1, Why.KEPT: 1}

    text = "\n".join(scoreboard_text.lines(board, NOW, every=True))
    assert "YOU: 3 adds" in text
    assert "the app had named him that morning: 2" in text
    assert "since the numbers' first add in that league, first 7 days, points in all: +53.0" in text
    assert "the simple choice, best season average: +12.0 over 1; lead +60.0 over 1" in text
    assert "Saved add calls on nobody's side" in text
    assert "add Add, drop Drop: 7 days +72.0, since +18.0" in text


def test_takes_are_scored_against_the_number_the_form_showed(scratch: tuple[str, Engine]) -> None:
    _, engine = scratch
    with Session(engine) as session, session.begin():
        w = World(session)

        def take(name: str, way: Direction | None, at: datetime, **more: Any) -> Take:
            fields: dict[str, Any] = {"horizon": None, "season": 2027} | more
            made = Take(
                user_id=w.owner, player_id=w.p[name], created_at=at, direction=way, text="words",
                **fields,
            )  # fmt: skip
            takes.save(session, made)
            return made

        first = take("Add", Direction.TRAIL, MORNING)
        changed = MORNING + timedelta(days=11)  # five games later
        take("Add", Direction.BEAT, changed, supersedes_id=first.id)
        week = {"horizon": Horizon.DAYS_7, "season": None}
        take("Star", Direction.TRAIL, MORNING, **week)
        take("Drop", None, MORNING)
        owner = w.owner
    with Session(engine) as session:
        # The bulk numbers are the form's, for a projected player and one ESPN leaves out.
        games = scoreboard_data._Boxes(session, 2027).games(POINTS)
        bulk, judged = scoreboard_data.expected_points(session, MORNING, POINTS, games)
        for pid in w.p.values():
            form = player_numbers.load(session, pid, now=MORNING, scoring=POINTS)
            assert bulk[pid] == pytest.approx(form.fantasy_expected)
        assert judged == frozenset(w.p.values())
        board = scoreboard_data.load(session, owner, NOW)
    got = {(s.player_name, s.take.direction): score for s, score in board.takes}
    wrong = got["Add", Direction.TRAIL]  # replaced, still counted: 30 a game against about 10
    assert (wrong.verdict, wrong.over, wrong.games, wrong.actual) == (Verdict.WRONG, True, 6, 30)
    assert got["Add", Direction.BEAT].why is NoVerdict.EARLY  # one game since
    star = got["Star", Direction.TRAIL]  # 40 a game against 39 and a bit
    assert (star.verdict, star.games, star.luck) == (Verdict.EXPECTED, 4, 0)
    assert got["Drop", None].why is NoVerdict.NO_DIRECTION
    text = "\n".join(scoreboard_text.lines(board, NOW))
    assert "YOUR TAKES: 4" in text
    assert "finished: right 0, about as expected 1, wrong 1, TOO EARLY TO TELL (under 20)" in text


@pytest.mark.parametrize(
    ("mine", "now", "result"),
    [
        (120.0, NOW, (Status.SCORED, None)),
        (100.0, NOW, (Status.CANT_GRADE, Reason.TIE)),
        (None, NOW, (Status.WAITING, Reason.NO_FINAL)),
        (None, NOW + timedelta(days=7), (Status.CANT_GRADE, Reason.NO_FINAL)),
    ],
)
def test_sleeper_odds_use_the_standings_final(
    scratch: tuple[str, Engine],
    mine: float | None,
    now: datetime,
    result: tuple[Status, Reason | None],
) -> None:
    _, engine = scratch
    with Session(engine) as session, session.begin():
        w = World(session)
        sleeper = w.league("Sleeper", Platform.SLEEPER, POINTS)
        # Its matchup points name the wrong winner, on purpose (ADR 0069).
        league_data.upsert_matchups(session, sleeper, [MatchupRecord(
            external_id="4", period=4, home=MatchupSide(team_external_id="T2", total_points=300.0),
            away=MatchupSide(team_external_id="T1", total_points=1.0),
        )])  # fmt: skip
        for week, totals in ((3, (500.0, 500.0)), (4, (500 + (mine or 0), 600.0))):
            if week == 3 or mine is not None:
                league_data.upsert_standings(session, sleeper, [
                    StandingsRecord(team_external_id=t, week=week, points_for=p, points_against=0)
                    for t, p in zip(("T1", "T2"), totals, strict=True)
                ])  # fmt: skip
        at = datetime(2026, 11, 9, 15, tzinfo=UTC)
        registry.record(session, Recommendation(
            created_at=at, league_id=sleeper, user_id=w.owner, platform=Platform.SLEEPER,
            format=LeagueFormat.POINTS, call_type=CallType.MATCHUP_ODDS, claim=Claim(text="win"),
            expected_value=1.0, confidence=0.7, baseline_call=Claim(text="coin flip"),
            inputs=CallInputs(projection_snapshot_ids=(), settings_version=1),
            producer=ENGINE_PRODUCER,
            outcome_window=OutcomeWindow(start=at + timedelta(hours=8),
                                         end=datetime(2026, 11, 16, 13, tzinfo=UTC)),
            first_tip_utc=at + timedelta(hours=8), detail={"week": 4},
        ), "matchup_odds:4:2026-11-09")  # fmt: skip
        owner = w.owner
    with Session(engine) as session:
        (graded,) = grader.grade_calls(session, owner, now).grades
    assert (graded.lift.status, graded.lift.reason) == result
    if mine == 120:
        assert graded.confidence.value == 1  # a win, whatever the matchup points say


def test_the_command_prints_the_board_first(
    scratch: tuple[str, Engine], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine = scratch
    with Session(engine) as session, session.begin():
        World(session)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(report_cli, "SystemClock", _Clock)
    out = run("--calls")
    assert "SCOREBOARD as of 2026-11-20 12:00 UTC, box scores through 2026-11-16" in out
    assert out.index("SCOREBOARD") < out.index("YOUR TAKES: 0") < out.index("LOCK OR PASS")
