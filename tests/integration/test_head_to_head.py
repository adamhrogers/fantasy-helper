"""The head-to-head card in the daily run (lock-in v2 stage 2): it shows, and when it or the
forecast or the weekly load breaks, only what it must be dropped (Postgres)."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.domain.league import Platform
from fantasy_helper.domain.recommendations import CallType
from fantasy_helper.domain.reports import Card, CardKind
from fantasy_helper.domain.users import User
from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.pipeline import daily as daily_module
from fantasy_helper.pipeline import weekly as weekly_module
from fantasy_helper.pipeline.daily import LeagueDaily, run_daily
from fantasy_helper.pipeline.ingest import run_ingest
from fantasy_helper.pipeline.preflight import Preflight
from fantasy_helper.pipeline.weekly import LeagueWeekly, head_to_head, run_weekly
from fantasy_helper.reports import daily as reports_daily
from fantasy_helper.reports.head_to_head import head_to_head_card
from fantasy_helper.storage.repositories import leagues
from fantasy_helper.storage.tables import PlayerGameStatRow, ProjectionValueRow, RecommendationRow
from tests.integration.test_daily_recap import WED, build_world
from tests.integration.test_ingest import (
    KEY,
    FixedClock,
    seed_snapshots,
    serve_fixtures,
    setup_owner,
)

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


@pytest.fixture
def session(engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


class Run:
    def __init__(self, session: Session, tmp_path: Path) -> None:
        self.session = session
        self.owner: User = setup_owner(session)
        for lg in leagues.list_for_user(session, self.owner.id):
            team = "1" if lg.platform is Platform.SLEEPER else "13"
            leagues.upsert(session, lg.model_copy(update={"my_team_external_id": team}))
        self.store = seed_snapshots(tmp_path / "raw")
        self.client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
        # Ingest once up front: the players it creates keep their ids, so a run that is rolled
        # back and a run that follows it log the same calls down to the ids inside them.
        run_ingest(
            self.session, self.client, store=self.store, user=self.owner, key=KEY,
            clock=FixedClock(),
        )  # fmt: skip

    def daily(self, clock: Any = None) -> LeagueDaily:
        result = run_daily(
            self.session, self.client, store=self.store, user=self.owner, key=KEY,
            clock=clock or FixedClock(),
        )  # fmt: skip
        (lock_in,) = [lg for lg in result.leagues if lg.lock_in]
        return lock_in

    def weekly(self) -> LeagueWeekly:
        result = run_weekly(
            self.session, self.client, store=self.store, user=self.owner, key=KEY,
            clock=FixedClock(),
        )  # fmt: skip
        (lock_in,) = [lg for lg in result.leagues if lg.league.platform is Platform.SLEEPER]
        assert lock_in.failure is None
        return lock_in

    def cards(self) -> list[Card]:
        report = self.daily().report
        assert report is not None
        return list(report.cards)


def ids(cards: list[Card]) -> list[str]:
    return [c.id for c in cards]


MESSAGE = "detail-that-must-never-be-logged"


def boom(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError(MESSAGE)


class Log:
    """Stands in for a module's logger (structlog caches loggers, so capture_logs can miss
    one): what it was asked to log, as given, with no processors adding anything."""

    def __init__(self) -> None:
        self.warnings: list[dict[str, Any]] = []

    def warning(self, event: str, **fields: Any) -> None:
        self.warnings.append({"event": event, **fields})

    def error(self, event: str, **fields: Any) -> None:
        self.warnings.append({"event": event, **fields})

    def info(self, *_args: Any, **_fields: Any) -> None:
        pass


def opponent_chance(cards: list[Card]) -> float | None:
    (card,) = [c for c in cards if c.kind is CardKind.OPPONENT_LOCKS]
    matchup = dict(card.data).get("matchup")
    if matchup is None:
        return None  # no forecast: the card says so by leaving the chance out
    assert isinstance(matchup, dict)
    chance = matchup["win_probability"]
    assert chance is None or isinstance(chance, float)
    return chance


def test_the_card_sits_between_the_recap_and_the_opponent_locks(
    session: Session, tmp_path: Path
) -> None:
    cards = Run(session, tmp_path).cards()
    kinds = [c.kind for c in cards]
    assert ids(cards).count("head-to-head") == 1
    at = ids(cards).index("head-to-head")
    assert kinds[at + 1] is CardKind.OPPONENT_LOCKS
    assert kinds[at - 1] in (CardKind.RECAP, CardKind.LOCK_OR_PASS)
    assert CardKind.OPPONENT_LOCKS not in kinds[:at]
    assert opponent_chance(cards) is not None


def lock_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in calls if c["call_type"] == CallType.LOCK_OR_PASS.value]


def registry(session: Session) -> list[dict[str, Any]]:
    """Every logged call, whole, without the fields that always differ between two runs (the
    generated id and the time it was logged). Two leagues can use the same key, so the league
    settles the order."""
    order = (RecommendationRow.dedupe_key, RecommendationRow.league_id)
    rows = session.scalars(select(RecommendationRow).order_by(*order)).all()
    return [
        {c.name: getattr(r, c.name) for c in RecommendationRow.__table__.columns}
        | {"id": None, "created_at": None}
        for r in rows
    ]


class Baseline:
    """A healthy run on the same world whose writes were rolled back, so a broken run that
    follows starts with an empty registry and can be compared with what a healthy one wrote."""

    def __init__(self, run: Run) -> None:
        with run.session.begin_nested() as savepoint:
            self.out = run.daily()
            self.cards = ids(list(self.out.report.cards))  # type: ignore[union-attr]
            self.chance = opponent_chance(list(self.out.report.cards))  # type: ignore[union-attr]
            self.calls = registry(run.session)
            savepoint.rollback()
        assert self.calls  # a baseline that logged nothing would prove nothing
        assert registry(run.session) == []  # and the next run starts from an empty registry


@pytest.mark.parametrize("broken", ["facts", "card", "forecast", "load"])
def test_a_failure_drops_only_what_depends_on_it(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    run = Run(session, tmp_path)
    base = Baseline(run)
    assert "head-to-head" in base.cards
    assert base.chance is not None

    loads: list[str] = []  # each load's platform: the other leagues' daily sheets load too

    def counting_load(*args: Any, **kwargs: Any) -> Any:
        loads.append(args[1].platform.value)
        return load_weekly(*args, **kwargs)

    monkeypatch.setattr(daily_module, "load_weekly", counting_load)
    if broken == "facts":
        monkeypatch.setattr(daily_module, "head_to_head", boom)
    elif broken == "card":
        monkeypatch.setattr(daily_module, "head_to_head_card", boom)
    elif broken == "forecast":
        monkeypatch.setattr(daily_module, "week_forecast", boom)
    else:
        monkeypatch.setattr(daily_module, "load_weekly", boom)

    out = run.daily()
    assert out.report is not None
    cards = list(out.report.cards)
    # What never goes: the lock calls (logged the same), the recap, the opponent-locks card.
    # The chance to win needs the forecast (ADR 0054), so it goes with it, and only with it.
    assert lock_calls(registry(session)) == lock_calls(base.calls)
    assert (registry(session) == base.calls) == (broken in ("facts", "card"))
    assert [i for i in base.cards if i != "head-to-head"] == [
        i for i in ids(cards) if i != "head-to-head"
    ]
    assert out.failure is None
    chance = opponent_chance(cards)
    if broken in ("facts", "card"):
        assert chance == base.chance  # the forecast is untouched
        assert "head-to-head" not in ids(cards)
        assert loads.count(SLEEPER) == 1  # one load serves both
    elif broken == "forecast":
        assert chance is None  # only the chance goes
        assert "head-to-head" in ids(cards)
        assert loads.count(SLEEPER) == 1
    else:
        assert chance is None
        assert "head-to-head" not in ids(cards)


def test_the_logged_calls_are_the_same_with_and_without_the_card(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Run(session, tmp_path)
    with monkeypatch.context() as m:
        m.setattr(daily_module, "head_to_head", lambda _ws: None)
        without = Baseline(run)
    assert "head-to-head" not in without.cards
    with_card = run.daily()  # from an empty registry too
    assert "head-to-head" in ids(list(with_card.report.cards))  # type: ignore[union-attr]
    assert registry(session) == without.calls
    assert with_card.calls == without.out.calls


# Wednesday 21:30 Eastern: his game (tip 19:30) has started, and is not in the scores yet.
WED_EVENING = datetime(2026, 11, 5, 1, 30, tzinfo=UTC)


def week_text(session: Session, world: Any, now: datetime) -> tuple[list[str], str]:
    """The real path: load the week, build the facts, build the card; every text the card says."""
    facts = head_to_head(load_weekly(session, world.league, now=now))
    assert facts is not None
    card = head_to_head_card(facts, daily=True)
    rows: Any = dict(card.data)["rows"]
    statuses = [
        side["status"] for row in rows for side in (row["mine"], row["theirs"]) if side is not None
    ]
    shown = card.model_copy(update={"data": {"rows": rows}})  # the words, not the typed facts
    return statuses, shown.model_dump_json()


def items(week: tuple[list[str], str]) -> list[str]:
    """The card's bullets with every number made a `#`: what is said, not how much."""
    bullets = json.loads(week[1])["items"]
    flat = [re.sub(r"avg \d+\.\d|not enough games", "avg", text) for text in bullets]
    return [re.sub(r"\d+(\.\d+)?", "#", text) for text in flat]


@pytest.mark.parametrize("projected", [True, False])
def test_todays_game_is_still_to_come_whether_or_not_it_has_started_or_been_scored(
    session: Session, projected: bool
) -> None:
    """Scores run through the day before the report, so a game today is "from today on" in the
    wording, never "left" and never "hasn't played yet": with or without its box score stored,
    with or without a projection, for both teams. Wednesday's game is today here."""
    world = build_world(session, lock_in=True)
    if not projected:
        for name in ("A", "B", "D", "E"):
            session.execute(
                delete(ProjectionValueRow).where(
                    ProjectionValueRow.player_id == world.players[name]
                )
            )
    scored = week_text(session, world, WED_EVENING)  # Wednesday's box scores are stored
    assert "from today on" in scored[1]
    session.execute(
        delete(PlayerGameStatRow).where(
            PlayerGameStatRow.player_id.in_(world.players.values()),
            PlayerGameStatRow.game_date == WED,
        )
    )
    session.flush()
    unscored = week_text(session, world, WED_EVENING)
    # The numbers move (a stored box score joins the season average and the estimate's blend),
    # the words and the games shown as played never do.
    assert items(scored) == items(unscored)
    for _statuses, text in (scored, unscored):
        assert "Wed" not in text  # today's game is never listed among the games played
        for wrong in ("Hasn't played", "hasn't played", "game left", "games left", "left"):
            assert wrong not in text
        assert "not locked" not in text.split("Not tapped")[-1].lower()
    assert len(scored[0]) == 4  # both teams' two starters, as said on the card


# ---- the warning events a failure leaves (platform and kind only, never the message)

SLEEPER = Platform.SLEEPER.value


def warned(log: Log) -> list[dict[str, Any]]:
    assert MESSAGE not in repr(log.warnings)
    return log.warnings


@pytest.mark.parametrize(
    ("broken", "events"),
    [
        ("facts", ["head_to_head_failed"]),
        ("card", ["head_to_head_failed"]),
        ("forecast", ["matchup_forecast_failed"]),
        ("load", ["matchup_forecast_failed"]),
    ],
)
def test_a_daily_failure_warns_with_the_platform_and_the_kind_only(
    session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    events: list[str],
) -> None:
    run = Run(session, tmp_path)
    log = Log()
    monkeypatch.setattr(daily_module, "log", log)
    target = {
        "facts": "head_to_head",
        "card": "head_to_head_card",
        "forecast": "week_forecast",
        "load": "load_weekly",
    }[broken]
    monkeypatch.setattr(daily_module, target, boom)
    run.daily()
    got = warned(log)
    sheets = [w for w in got if w["event"] == "daily_sheet_failed"]
    # The other two leagues have a forecast too, for their main screens (ADR 0054).
    platforms = [SLEEPER, "espn", "espn"] if broken == "forecast" else [SLEEPER]
    others = [w for w in got if w not in sheets]
    assert sorted(others, key=str) == sorted(
        ({"event": e, "platform": p, "kind": "bug"} for e in events for p in platforms), key=str
    )
    # A broken weekly load also costs each other league's daily sheet (ADR 0042), never the report.
    sheet_failed = {
        "event": "daily_sheet_failed",
        "platform": "espn",
        "step": "load",
        "kind": "bug",
    }
    assert sheets == ([sheet_failed] * 2 if broken == "load" else [])


# ---- the weekly overview


def test_the_weekly_overview_has_the_facts_and_the_card_after_the_matchup(
    session: Session, tmp_path: Path
) -> None:
    week = Run(session, tmp_path).weekly()
    assert week.sheet is not None
    assert week.report is not None
    facts = week.sheet.head_to_head
    assert facts is not None
    assert facts.rows
    cards = ids(list(week.report.cards))
    assert cards.count("head-to-head") == 1
    at = cards.index("head-to-head")
    after = {"weekly-matchup", "weekly-mismatch"} & set(cards)
    assert after
    assert all(cards.index(c) < at for c in after)  # after the matchup (and the mismatch) card
    assert cards[at + 1] == "weekly-games"  # and before the games card, which follows directly
    (card,) = [c for c in week.report.cards if c.id == "head-to-head"]
    assert dict(card.data)["opponent"] == facts.opponent


def test_a_weekly_facts_failure_drops_only_the_card(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Run(session, tmp_path)
    with session.begin_nested() as savepoint:
        healthy = run.weekly()
        calls = registry(session)
        savepoint.rollback()
    assert calls  # a baseline that logged nothing would prove nothing
    assert registry(session) == []
    assert healthy.report is not None
    assert healthy.sheet is not None
    assert healthy.sheet.head_to_head is not None
    log = Log()
    monkeypatch.setattr(weekly_module, "log", log)
    monkeypatch.setattr(weekly_module, "head_to_head", boom)
    broken = run.weekly()
    assert broken.sheet is not None
    assert broken.report is not None
    assert broken.sheet.head_to_head is None
    assert [c.id for c in broken.report.cards] == [
        c.id for c in healthy.report.cards if c.id != "head-to-head"
    ]
    assert registry(session) == calls
    assert (broken.calls, broken.new_calls) == (healthy.calls, healthy.new_calls)
    # The patched function is asked for every league (it is the real one that returns nothing
    # for a league that isn't lock-in), so each league warns once, with these fields only.
    events = warned(log)
    assert all(set(e) == {"event", "platform", "kind"} for e in events)
    assert all(e["event"] == "head_to_head_failed" and e["kind"] == "bug" for e in events)
    assert sorted(e["platform"] for e in events) == ["espn", "espn", SLEEPER]


class WeekStartClock:
    """Monday morning, before the week's first game: nobody has played yet."""

    def now(self) -> datetime:
        return datetime(2026, 11, 2, 14, 0, tzinfo=UTC)


@pytest.mark.parametrize("recap", [True, False])
def test_the_card_shows_before_anyone_has_played_and_changes_nothing_else(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recap: bool
) -> None:
    """The opponent-locks card needs an opponent starter who has played; this one doesn't. With
    the opponent stored and nobody played, the head-to-head card shows alone, and "lock-in-none"
    (which depends on the lock and recap cards only) shows exactly when it would without it:
    with a recap to show it doesn't, and with none (the recap is switched off here) it does."""
    if not recap:
        monkeypatch.setattr(reports_daily, "_recap", lambda *_a, **_k: None)
    # Before the recorded snapshots there are no projections, which would hold the calls (ADR 0057).
    monkeypatch.setattr(daily_module, "preflight", lambda *_a: Preflight())
    run = Run(session, tmp_path)
    with monkeypatch.context() as m:
        m.setattr(daily_module, "head_to_head", lambda _ws: None)
        without = ids(list(run.daily(WeekStartClock()).report.cards))  # type: ignore[union-attr]
    with_card = run.daily(WeekStartClock())
    assert with_card.report is not None
    cards = list(with_card.report.cards)
    assert "head-to-head" in ids(cards)
    assert CardKind.OPPONENT_LOCKS not in [c.kind for c in cards]
    assert ("lock-in-none" in without) is (not recap)
    assert [i for i in ids(cards) if i != "head-to-head"] == without
    if not recap:
        assert ids(cards).index("head-to-head") == ids(cards).index("lock-in-none") + 1
    (card,) = [c for c in cards if c.id == "head-to-head"]
    text = card.model_dump_json()
    assert "No game before today" in text
    assert "Not tapped (" not in text  # nobody has played, so nobody is untapped-after-playing
