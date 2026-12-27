"""Player news: who is asked about, what is saved, and that nothing in it stops a run (ADR 0058)."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.espn import mapper
from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.records import NewsRecord, PlayerKey
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.pipeline import news as news_pipeline
from fantasy_helper.pipeline.daily import daily_summary, run_daily
from fantasy_helper.pipeline.fixtures import NEWS_PLAYER
from fantasy_helper.pipeline.news import NewsBudget, NewsResult, load_news
from fantasy_helper.storage.repositories import leagues, news, players, raw_loads
from fantasy_helper.storage.tables import (
    PlayerNewsRow,
    PlayerRow,
    ProjectionValueRow,
    RawLoadRow,
    RosterEntryRow,
)
from tests.integration.test_daily_sheets import Recorded
from tests.integration.test_ingest import KEY, FixedClock, serve_fixtures

pytestmark = pytest.mark.db

NOW = FixedClock().now()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _s: None)


type Answer = Callable[[str], httpx.Response]


def feed(espn_id: str, *notes: tuple[int, datetime, str]) -> httpx.Response:
    return httpx.Response(200, json={"feed": [
        {"id": i, "type": "Rotowire", "playerId": int(espn_id), "headline": text, "story": "Why.",
         "published": f"{at:%Y-%m-%dT%H:%M:%SZ}", "lastModified": f"{at:%Y-%m-%dT%H:%M:%SZ}"}
        for i, at, text in notes
    ]})  # fmt: skip


class World:
    """The recorded leagues after one morning, with a news source the test controls."""

    def __init__(self, session: Session, tmp_path: Path) -> None:
        self.session = session
        self.recorded = Recorded(session, tmp_path)
        self.asked: list[str] = []
        self.timeouts: list[float] = []
        self.first = self.recorded.run()
        session.execute(delete(PlayerNewsRow))

    def load(self, answer: Answer, *, budget: NewsBudget | None = None) -> NewsResult:
        self.asked, self.timeouts = [], []

        def handler(request: httpx.Request) -> httpx.Response:
            espn_id = request.url.params["playerId"]
            self.asked.append(espn_id)
            self.timeouts.append(request.extensions["timeout"]["read"])
            return answer(espn_id)

        client = _http.make_client(transport=httpx.MockTransport(handler))
        return load_news(
            self.session, client, store=self.recorded.store,
            user_leagues=leagues.list_for_user(self.session, self.recorded.owner.id), now=NOW,
            budget=budget,
        )  # fmt: skip

    def rows(self) -> int:
        return self.session.scalar(select(func.count()).select_from(PlayerNewsRow)) or 0

    def dates(self) -> dict[str, datetime]:
        store = self.recorded.store
        key = store.keys("espn", "players_projections")[-1]
        return mapper.map_news_dates(json.loads(store.get(key)))


def test_the_morning_run_saves_the_recorded_notes(session: Session, tmp_path: Path) -> None:
    result = Recorded(session, tmp_path).run()
    assert result.news is not None
    assert result.news.failure is None
    assert result.news.due == result.news.fetched > 1
    jokic = players.resolve_external(session, IdSource.ESPN.value, [NEWS_PLAYER])[NEWS_PLAYER]
    rows = list(session.scalars(select(PlayerNewsRow)))
    assert len(rows) == result.news.written > 0
    assert {(r.player_id, r.provider, r.season) for r in rows} == {(jokic, "rotowire", 2027)}
    assert all(r.headline.startswith("headline, ") for r in rows)  # never a video's
    detail, problems = daily_summary(result, 1)
    assert f"News: {len(rows)} notes from" in detail
    assert not [p for p in problems if "news" in p]


def test_only_a_player_with_a_newer_note_is_asked_about_again(
    session: Session, tmp_path: Path
) -> None:
    world = World(session, tmp_path)
    dates = world.dates()
    note = lambda pid: feed(pid, (int(pid), dates[pid], "Out tonight."))  # noqa: E731
    first = world.load(note)
    assert first.due == len(world.asked) == world.rows() > 1

    assert world.load(note).due == 0
    assert world.asked == []

    session.execute(delete(PlayerNewsRow).where(PlayerNewsRow.external_id == NEWS_PLAYER))
    assert world.load(note).written == 1
    assert world.asked == [NEWS_PLAYER]


def test_everyone_is_asked_about_and_rostered_players_first(
    session: Session, tmp_path: Path
) -> None:
    world = World(session, tmp_path)
    session.execute(delete(ProjectionValueRow))  # being projected doesn't matter
    dates = world.dates()
    known = players.resolve_external(session, IdSource.ESPN.value, list(dates))
    dropped = {pid for espn_id, pid in known.items() if int(espn_id) % 2}
    session.execute(delete(RosterEntryRow).where(RosterEntryRow.player_id.in_(dropped)))
    note = lambda pid: feed(pid, (int(pid), dates[pid], "Out tonight."))  # noqa: E731
    world.load(note)
    this_season = {i for i in known if dates[i] > datetime(2026, 8, 1, tzinfo=UTC)}
    assert set(world.asked) == this_season
    on_a_team = [known[i] not in dropped for i in world.asked]
    assert set(on_a_team) == {True, False}
    assert on_a_team == sorted(on_a_team, reverse=True)


def test_the_table_comes_back_from_the_raw_files_without_asking(
    session: Session, tmp_path: Path
) -> None:
    world = World(session, tmp_path)
    dates = world.dates()
    world.load(lambda pid: feed(pid, (int(pid), dates[pid], "Out tonight.")))
    saved = world.rows()
    session.execute(delete(PlayerNewsRow))
    session.execute(delete(RawLoadRow).where(RawLoadRow.dataset == "espn/player_news"))
    # The recorded feed's own notes are in the raw files too, from the world's first morning.
    result = world.load(lambda _pid: httpx.Response(500))
    assert world.asked == []
    assert world.rows() >= saved
    assert result.failure is None


def test_a_note_from_another_season_is_left_out(session: Session, tmp_path: Path) -> None:
    world = World(session, tmp_path)
    world.load(lambda pid: feed(pid, (int(pid), datetime(2026, 2, 1, tzinfo=UTC), "Old.")))
    assert world.asked
    assert world.rows() == 0


def test_when_espn_stops_answering_it_gives_up_and_keeps_what_it_has(
    session: Session, tmp_path: Path
) -> None:
    world = World(session, tmp_path)
    dates = world.dates()

    def answer(pid: str) -> httpx.Response:
        if len(world.asked) > 2:
            return httpx.Response(503)
        return feed(pid, (int(pid), dates[pid], "Out tonight."))

    result = world.load(answer)
    assert (result.fetched, result.failed) == (2, news_pipeline.GIVE_UP_AFTER)
    assert result.waiting == result.due - 5
    assert result.failure is FailureKind.SERVER_ERROR
    assert world.rows() == 2


def test_one_bad_answer_costs_only_that_player(session: Session, tmp_path: Path) -> None:
    world = World(session, tmp_path)
    dates = world.dates()
    result = world.load(
        lambda pid: (
            httpx.Response(200, json={"feed": [{"type": "Rotowire"}]})
            if pid == NEWS_PLAYER
            else feed(pid, (int(pid), dates[pid], "Out tonight."))
        )
    )
    assert (result.failed, result.failure) == (1, FailureKind.FORMAT_CHANGED)
    assert world.rows() == result.fetched == result.due - 1


def test_rostered_players_go_first_when_time_runs_out(session: Session, tmp_path: Path) -> None:
    world = World(session, tmp_path)
    old = lambda pid: feed(pid, (int(pid), datetime(2026, 2, 1, tzinfo=UTC), "Old."))  # noqa: E731
    everyone = world.load(old)  # nothing is saved, so the same players are due again
    order = list(world.asked)
    ticks = iter(range(100))  # each answer takes a second
    budget = NewsBudget(seconds=3, clock=lambda: next(ticks))
    result = world.load(old, budget=budget)
    assert len(world.asked) == 3
    assert world.timeouts == [3, 2, 1]  # no answer may outlast the time left
    assert world.asked == order[: len(world.asked)]
    assert 0 < len(world.asked) < everyone.due
    assert result.failure is None
    assert result.waiting == result.due - len(world.asked)

    # Another attempt at the same run gets no more time.
    assert world.load(old, budget=budget).waiting == everyone.due
    assert world.asked == []


def test_a_renamed_kind_of_note_is_reported(session: Session, tmp_path: Path) -> None:
    world = World(session, tmp_path)
    result = world.load(lambda _pid: httpx.Response(200, json={"feed": [{"type": "RotoWire"}]}))
    assert (result.fetched, result.failed) == (0, news_pipeline.NOBODY_WORKED)
    assert result.failure is FailureKind.FORMAT_CHANGED


def test_players_who_always_fail_never_hold_up_the_rest(session: Session, tmp_path: Path) -> None:
    world = World(session, tmp_path)
    dates = world.dates()

    def answer(pid: str) -> httpx.Response:
        if len(world.asked) <= 5:
            return httpx.Response(404)
        return feed(pid, (int(pid), dates[pid], "Out tonight."))

    result = world.load(answer)
    assert (result.failed, result.waiting) == (5, 0)
    assert result.fetched == world.rows() == result.due - 5 > 0


def test_a_player_list_without_news_dates_is_reported(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(session, tmp_path)
    monkeypatch.setattr(mapper, "map_news_dates", lambda _data: {})
    result = world.load(lambda _pid: httpx.Response(500))
    assert world.asked == []
    assert result.failure is FailureKind.FORMAT_CHANGED


def test_a_query_postgres_refuses_never_spoils_the_run(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(s: Session, dataset: str) -> set[str]:
        if dataset == "espn/player_news":
            s.execute(text("select * from no_such_table"))
        return real(s, dataset)

    real = raw_loads.loaded_keys
    monkeypatch.setattr(raw_loads, "loaded_keys", refused)
    result = Recorded(session, tmp_path).run()
    assert result.news is not None
    assert result.news.failure is not None
    assert all(lg.report is not None for lg in result.leagues)


def test_calls_are_stamped_after_the_news_not_before(session: Session, tmp_path: Path) -> None:
    class Moving:
        at = NOW

        def now(self) -> datetime:
            return self.at

    clock = Moving()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "site.api.espn.com":
            clock.at = NOW + timedelta(minutes=4)
        return serve_fixtures(request)

    recorded = Recorded(session, tmp_path)
    result = run_daily(
        session, _http.make_client(transport=httpx.MockTransport(handler)), store=recorded.store,
        user=recorded.owner, key=KEY, clock=clock,
    )  # fmt: skip
    assert result.reports
    assert {r.generated_at for r in result.reports} == {clock.at}


def test_broken_news_never_stops_the_run(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise OperationalError("select", {}, Exception("gone"))

    monkeypatch.setattr(news, "latest_published", broken)
    recorded = Recorded(session, tmp_path)
    result = recorded.run()
    assert all(lg.report is not None for lg in result.leagues)
    assert result.retryable_failures() == 0  # not worth running the leagues again for
    _, problems = daily_summary(result, 1)
    assert [p for p in problems if p.startswith("player news is missing (")]


def test_a_news_source_that_refuses_connections_never_stops_the_run(
    session: Session, tmp_path: Path
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "site.api.espn.com":
            raise httpx.ConnectError("refused")
        return serve_fixtures(request)

    recorded = Recorded(session, tmp_path)
    result = run_daily(
        session, _http.make_client(transport=httpx.MockTransport(handler)), store=recorded.store,
        user=recorded.owner, key=KEY, clock=FixedClock(),
    )  # fmt: skip
    assert all(lg.report is not None for lg in result.leagues)
    assert result.news is not None
    assert result.news.failure is FailureKind.NETWORK


def test_a_correction_replaces_the_note_and_an_older_copy_never_does(session: Session) -> None:
    player = PlayerRow(id=uuid4(), full_name="Test Player", nba_team="BOS", positions=["PG"])
    session.add(player)
    session.flush()

    def save(headline: str, modified: datetime, published: datetime = NOW) -> int:
        record = NewsRecord(
            player=PlayerKey(source=IdSource.ESPN, external_id="1"), external_id="9",
            headline=headline, body="a\x00b", published_at=published, modified_at=modified,
        )  # fmt: skip
        return news.save(
            session, provider="rotowire", season=2027, seen_at=NOW, rows=[(record, player.id)]
        )

    assert save("Questionable.", NOW) == 1
    assert save("Questionable.", NOW) == 0
    assert save("Out.", NOW + timedelta(minutes=5)) == 1
    assert save("Questionable.", NOW) == 0
    row = session.scalars(select(PlayerNewsRow)).one()
    assert (row.headline, row.body) == ("Out.", "ab")

    later = NOW + timedelta(hours=2)  # reissued under the same ID
    assert save("Out.", later, later) == 1
    assert news.latest_published(session, "rotowire") == {player.id: later}
