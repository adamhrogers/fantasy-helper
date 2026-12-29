"""Takes against Postgres: saved, replaced and listed by their owner only, and never edited
(ADR 0013). The API is called the way the app calls it."""

import json
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from starlette.types import Message, Receive, Scope, Send

from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.league import (
    CategoryRule,
    LeagueRules,
    LineupMode,
    RosterSlot,
    ScoringBonus,
    ScoringRules,
    ScoringType,
)
from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.records import PlayerKey, RulesRecord
from fantasy_helper.domain.stats import Stat
from fantasy_helper.domain.takes import Direction, Horizon, Take
from fantasy_helper.storage.repositories import league_data, players, takes
from fantasy_helper.storage.tables import (
    NbaGameRow,
    PlayerExternalIdRow,
    PlayerGameStatRow,
    PlayerRow,
    ProjectionSnapshotRow,
    ProjectionValueRow,
    TakeRow,
    UserRow,
)
from tests.integration.test_api import Person, make_client

pytestmark = pytest.mark.db


@pytest.fixture
def people(engine: Engine) -> Iterator[tuple[Person, Person]]:
    with Session(engine) as session, session.begin():
        a, b = Person(session, "Ana"), Person(session, "Ben")
    yield a, b
    with Session(engine) as session, session.begin():  # the API committed: clean up by hand
        session.execute(delete(UserRow).where(UserRow.id.in_([a.user.id, b.user.id])))


@pytest.fixture
def two_players(engine: Engine, people: tuple[Person, Person]) -> Iterator[tuple[UUID, UUID]]:
    one, two = uuid4(), uuid4()
    with Session(engine) as session, session.begin():
        session.add(PlayerRow(id=one, full_name="Player One", positions=["PG"]))
        session.add(PlayerRow(id=two, full_name="Player Two", positions=["C"]))
    yield one, two
    with Session(engine) as session, session.begin():
        # Takes go only with their users, so those go first.
        session.execute(delete(UserRow).where(UserRow.id.in_([p.user.id for p in people])))
        session.execute(delete(PlayerRow).where(PlayerRow.id.in_([one, two])))


@pytest.fixture
def client(engine: Engine) -> Iterator[TestClient]:
    with make_client(engine) as client:
        yield client


def body(player: UUID, **replace: Any) -> dict[str, Any]:
    fields = {"player_id": str(player), "direction": "beat", "horizon_days": 14, "conviction": 4,
              "text": "He is about to break out"}  # fmt: skip
    return fields | {k: str(v) if isinstance(v, UUID) else v for k, v in replace.items()}


def put(client: TestClient, person: Person, take_id: UUID, fields: dict[str, Any]) -> Any:
    # json.dumps escapes half an emoji, which httpx's own `json=` can't send.
    headers = person.headers() | {"Content-Type": "application/json"}
    return client.put(f"/v1/takes/{take_id}", headers=headers, content=json.dumps(fields))


def listed(client: TestClient, person: Person) -> list[dict[str, Any]]:
    got = client.get("/v1/takes", headers=person.headers())
    assert got.status_code == 200
    found: list[dict[str, Any]] = got.json()["takes"]
    return found


def test_the_routes_need_a_sign_in(client: TestClient) -> None:
    assert client.get("/v1/takes").status_code == 401
    assert client.put(f"/v1/takes/{uuid4()}", json={}).status_code == 401


def test_a_take_is_saved_replaced_and_listed(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, _ = people
    first, second = uuid4(), uuid4()
    saved = put(client, ana, first, body(two_players[0], text="  He is about to break out "))
    assert saved.status_code == 200
    take = saved.json()
    assert listed(client, ana) == [take]
    assert take["player_name"] == "Player One"
    assert take["text"] == "He is about to break out"
    assert (take["direction"], take["horizon_days"], take["conviction"]) == ("beat", 14, 4)
    assert take["supersedes_id"] is None
    assert take["superseded_by_id"] is None

    changed = put(
        client, ana, second,
        body(two_players[0], direction="trail", horizon_days=7, text="Never mind",
             supersedes_id=first),
    )  # fmt: skip
    assert changed.status_code == 200
    newest, oldest = listed(client, ana)
    assert newest == changed.json()
    assert newest["supersedes_id"] == str(first)
    # The old one is as it was, and says what replaced it: both can be graded.
    assert oldest == take | {"superseded_by_id": str(second)}


@pytest.fixture
def season_games(engine: Engine) -> Iterator[tuple[datetime, datetime]]:
    """This season's next and last games. Last season's and next season's are there too."""
    soon, last = utc_now() + timedelta(hours=5), utc_now() + timedelta(days=90)
    tips = ((2026, soon - timedelta(days=300)), (2027, soon - timedelta(days=6)),
            (2027, soon - timedelta(days=4)), (2027, soon - timedelta(days=2)), (2027, soon),
            (2027, last), (2028, last + timedelta(days=200)))  # fmt: skip
    ids = [uuid4() for _ in tips]
    with Session(engine) as session, session.begin():
        for game_id, (season, tip) in zip(ids, tips, strict=True):
            session.add(
                NbaGameRow(id=game_id, season=season, espn_game_id=f"take-{game_id}",
                           scoring_period=1, tip_utc=tip, home_team="BOS", away_team="NYK")
            )  # fmt: skip
    yield soon, last
    with Session(engine) as session, session.begin():
        session.execute(delete(NbaGameRow).where(NbaGameRow.id.in_(ids)))


def test_a_take_for_the_rest_of_the_season_is_up_with_its_last_game(
    client: TestClient, engine: Engine, people: tuple[Person, Person],
    two_players: tuple[UUID, UUID], season_games: tuple[datetime, datetime],
) -> None:  # fmt: skip
    ana, _ = people
    take_id = uuid4()
    reason = "His minutes went up while a teammate is out, and he kept them. " * 7
    sent = body(two_players[0], horizon_days=None, text=reason)
    saved = put(client, ana, take_id, sent)
    assert saved.status_code == 200
    assert saved.json()["horizon_days"] is None
    assert datetime.fromisoformat(saved.json()["window_end"]) == season_games[1]
    assert put(client, ana, take_id, sent).json() == saved.json()  # a retry
    with Session(engine) as session:
        assert session.scalar(select(TakeRow.season).where(TakeRow.id == take_id)) == 2027
    # He can change his mind about how long, and both stay.
    shorter = put(client, ana, uuid4(), body(two_players[0], supersedes_id=take_id)).json()
    assert [t["horizon_days"] for t in listed(client, ana)] == [14, None]
    assert shorter["supersedes_id"] == str(take_id)


def test_a_retry_after_the_seasons_last_game_still_finds_the_take(
    client: TestClient, engine: Engine, people: tuple[Person, Person],
    two_players: tuple[UUID, UUID], season_games: tuple[datetime, datetime],
) -> None:  # fmt: skip
    ana, ben = people
    take_id = uuid4()
    sent = body(two_players[0], horizon_days=None)
    assert put(client, ana, take_id, sent).status_code == 200
    this_season = NbaGameRow.season == 2027
    with Session(engine) as session, session.begin():  # the season is over, the next one is known
        session.execute(
            update(NbaGameRow).where(this_season)
            .values(tip_utc=NbaGameRow.tip_utc - timedelta(days=100))
        )  # fmt: skip
    again = put(client, ana, take_id, sent)
    assert again.status_code == 200
    assert again.json() == listed(client, ana)[0]
    assert put(client, ana, take_id, sent | {"conviction": 1}).status_code == 409
    assert put(client, ben, take_id, sent).status_code == 409  # and says nothing about hers


def test_how_long_a_take_holds_is_never_guessed(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, _ = people
    sent = body(two_players[0])
    del sent["horizon_days"]
    assert put(client, ana, uuid4(), sent).status_code == 422  # left out isn't "all season"
    after = put(client, ana, uuid4(), body(two_players[0], horizon_days=None))
    assert after.status_code == 422  # no season is under way
    assert after.json()["detail"] == "no games left this season"
    assert listed(client, ana) == []


def test_the_database_keeps_a_take_to_days_or_a_season(
    engine: Engine, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    for days, season in ((None, None), (7, 2027)):
        row = TakeRow(
            id=uuid4(), user_id=people[0].user.id, player_id=two_players[0], created_at=utc_now(),
            direction="beat", horizon_days=days, season=season, conviction=3, text="Made up",
        )  # fmt: skip
        with Session(engine) as session:
            session.add(row)
            with pytest.raises(IntegrityError, match="days_or_season"):
                session.flush()


def test_players_are_found_by_part_of_a_name(
    engine: Engine, client: TestClient, people: tuple[Person, Person]
) -> None:
    ana, _ = people
    made = {name: uuid4() for name in ("Zeb Moray-Bowles", "Žeb Doncić", "Z.J. Zebley Jr.")}
    with Session(engine) as session, session.begin():
        for name, player_id in made.items():
            team = None if name.startswith("Zeb") else "TOR"
            session.add(PlayerRow(id=player_id, full_name=name, nba_team=team, positions=["PF"]))
        session.flush()
        session.add(
            PlayerExternalIdRow(source="espn", external_id="take-1", match_method="primary",
                                player_id=made["Žeb Doncić"])
        )  # fmt: skip

    def found(typed: str) -> list[dict[str, Any]]:
        got = client.get("/v1/players", params={"q": typed}, headers=ana.headers())
        assert got.status_code == 200
        players: list[dict[str, Any]] = got.json()["players"]
        return players

    try:
        assert client.get("/v1/players", params={"q": "zeb"}).status_code == 401
        # On an NBA team first, then by name.
        assert [p["name"] for p in found("zeb")] == [
            "Z.J. Zebley Jr.", "Žeb Doncić", "Zeb Moray-Bowles",
        ]  # fmt: skip
        assert [p["name"] for p in found("mor bow")] == ["Zeb Moray-Bowles"]
        assert [p["name"] for p in found("zj zebley")] == ["Z.J. Zebley Jr."]
        assert found("zeb doncic") == [
            {"id": str(made["Žeb Doncić"]), "name": "Žeb Doncić", "team": "TOR",
             "positions": ["PF"], "espn_id": "take-1"}
        ]  # fmt: skip
        assert found("oncic") == found("z") == found(" ") == found("%") == []
    finally:
        with Session(engine) as session, session.begin():
            session.execute(delete(PlayerRow).where(PlayerRow.id.in_(made.values())))


def test_one_user_can_neither_read_nor_replace_nor_overwrite_anothers_take(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, ben = people
    anas = uuid4()
    before = put(client, ana, anas, body(two_players[0], text="Ana's private words")).json()
    assert listed(client, ben) == []

    # Replacing it looks exactly like replacing a take that doesn't exist.
    stolen = put(client, ben, uuid4(), body(two_players[0], supersedes_id=anas))
    missing = put(client, ben, uuid4(), body(two_players[0], supersedes_id=uuid4()))
    assert stolen.status_code == missing.status_code == 404
    assert stolen.json() == missing.json()

    # Neither different words nor the very same ones under her id get him her take back.
    for words in ("Ben's words", "Ana's private words"):
        taken = put(client, ben, anas, body(two_players[0], text=words))
        assert taken.status_code == 409
        assert "Ana" not in taken.text

    assert listed(client, ben) == []
    assert listed(client, ana) == [before]

    # The same player, his own take: separate lists.
    bens = put(client, ben, uuid4(), body(two_players[0], text="Ben's words")).json()
    assert listed(client, ben) == [bens]
    assert listed(client, ana) == [before]


def test_a_retry_saves_one_take_and_the_same_id_cant_say_something_else(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, _ = people
    first, second = uuid4(), uuid4()
    original = body(two_players[0])
    saved = put(client, ana, first, original).json()
    assert put(client, ana, first, original).json() == saved  # with its first time
    replacement = body(two_players[0], conviction=1, supersedes_id=first)
    replaced = put(client, ana, second, replacement)
    assert put(client, ana, second, replacement).json() == replaced.json()
    # A late retry of the first one still answers with it, now marked as replaced.
    late = put(client, ana, first, original)
    assert late.status_code == 200
    assert late.json() == saved | {"superseded_by_id": str(second)}
    assert put(client, ana, first, body(two_players[0], conviction=5)).status_code == 409
    assert len(listed(client, ana)) == 2


def test_a_take_is_replaced_once_and_by_a_take_on_the_same_player(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, _ = people
    first = uuid4()
    put(client, ana, first, body(two_players[0]))
    other_player = put(client, ana, uuid4(), body(two_players[1], supersedes_id=first))
    assert other_player.status_code == 422
    assert put(client, ana, first, body(two_players[0], supersedes_id=first)).status_code == 409
    itself = uuid4()
    assert put(client, ana, itself, body(two_players[0], supersedes_id=itself)).status_code == 404
    again = body(two_players[0], supersedes_id=first)
    assert put(client, ana, uuid4(), again).status_code == 200
    assert put(client, ana, uuid4(), again).status_code == 409
    assert len(listed(client, ana)) == 2


def test_two_replacements_at_the_same_moment_save_one(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, _ = people
    first = uuid4()
    put(client, ana, first, body(two_players[0]))
    again = body(two_players[0], supersedes_id=first)
    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(lambda _: put(client, ana, uuid4(), again).status_code, range(4)))
    assert sorted(codes) == [200, 409, 409, 409]
    assert len(listed(client, ana)) == 2


def test_a_take_can_be_only_a_player_and_words(
    client: TestClient, engine: Engine, people: tuple[Person, Person],
    two_players: tuple[UUID, UUID], season_games: tuple[datetime, datetime],
) -> None:  # fmt: skip
    ana, _ = people
    words = body(two_players[0], direction=None, conviction=None, horizon_days=None, text="x" * 999)
    first = uuid4()
    saved = put(client, ana, first, words)
    assert saved.status_code == 200
    assert (saved.json()["direction"], saved.json()["conviction"]) == (None, None)
    assert put(client, ana, first, words).json() == saved.json()  # a retry
    # Picking a side later is a change of mind, like any other.
    assert put(client, ana, first, words | {"direction": "beat"}).status_code == 409
    sided = put(client, ana, uuid4(), body(two_players[0], supersedes_id=first))
    assert sided.json()["direction"] == "beat"
    # Left out isn't "no side": a forgotten field is refused.
    for name in ("direction", "conviction"):
        sent = body(two_players[1])
        del sent[name]
        assert put(client, ana, uuid4(), sent).status_code == 422


def save_scoring(session: Session, person: Person, scoring: ScoringRules) -> None:
    rules = LeagueRules(team_count=10, scoring=scoring, lineup_mode=LineupMode.DAILY,
                        roster_slots=(RosterSlot.named("UTIL", 1),))  # fmt: skip
    league_data.save_rules(session, person.league.id, RulesRecord(rules=rules), utc_now())


def test_a_players_numbers_are_his_average_and_the_apps_estimate(
    client: TestClient, engine: Engine, people: tuple[Person, Person],
    two_players: tuple[UUID, UUID], season_games: tuple[datetime, datetime],
) -> None:  # fmt: skip
    ana, ben = people
    him, unprojected = two_players
    star, bench, ghost, snapshot = uuid4(), uuid4(), uuid4(), uuid4()

    def numbers(player: UUID, **asked: Any) -> dict[str, Any]:
        got = client.get(f"/v1/players/{player}/numbers", headers=ana.headers(), params=asked)
        assert got.status_code == 200
        found: dict[str, Any] = got.json()
        return found

    assert client.get(f"/v1/players/{him}/numbers").status_code == 401
    nothing = {
        "games": 0,
        "so_far": None,
        "expected": None,
        "projection": None,
        "fantasy_points": None,
    }
    assert numbers(him) == numbers(uuid4()) == nothing

    with Session(engine) as session, session.begin():
        for n, player in enumerate((star, bench, ghost)):
            session.add(PlayerRow(id=player, full_name=f"Extra {n}", positions=["C"]))
        # Pulled ahead of any other test's.
        session.add(
            ProjectionSnapshotRow(id=snapshot, provider="espn", scope="season", season=2027,
                                  pulled_at=utc_now(), raw_key=f"take-{snapshot}")
        )  # fmt: skip
        session.flush()
        for player, points in ((him, 9.0), (star, 30.0), (bench, 2.0), (ghost, 0.5)):
            session.add(ProjectionValueRow(snapshot_id=snapshot, player_id=player, pts=points))
    try:
        before = numbers(him)
        assert (before["games"], before["so_far"]) == (0, None)
        assert before["expected"]["points"] == 9
        assert before["projection"] == "espn"
        assert numbers(unprojected) == nothing  # a stand-in alone isn't a number about him

        with Session(engine) as session, session.begin():
            games = session.scalars(
                select(NbaGameRow).where(NbaGameRow.espn_game_id.like("take-%"))
                .order_by(NbaGameRow.tip_utc)
            ).all()  # fmt: skip
            # Last season's doesn't count, nor does a game he sat out, nor one from today.
            lines: tuple[float | None, ...] = (99.0, None, 10.0, 25.0, 60.0)
            for game, scored in zip(games, lines, strict=False):
                for player in (him, unprojected, star, bench):
                    session.add(
                        PlayerGameStatRow(
                            player_id=player, game_id=game.id, season=game.season,
                            game_date=game.tip_utc.date(), scoring_period=1,
                            played=scored is not None, pts=scored,
                        )
                    )  # fmt: skip
        after = numbers(him)
        assert (after["games"], after["so_far"]["points"]) == (2, 17.5)
        older = 0.5 ** (1 / 15)  # his latest game counts most, ESPN's projection as 4 games
        estimate = (10 * older + 25 + 9 * 4) / (older + 1 + 4)
        assert after["expected"]["points"] == pytest.approx(estimate)
        assert (after["projection"], numbers(unprojected)["projection"]) == ("espn", "stand_in")
        # In a points league his fantasy points too: here a point counts double, plus 5 for 20.
        assert numbers(him, league_id=ana.league.id) == after  # its rules aren't loaded yet
        with Session(engine) as session, session.begin():
            doubled = ScoringRules(
                scoring_type=ScoringType.POINTS,
                weights={Stat.POINTS: 2.0},
                bonuses=(ScoringBonus(stat=Stat.POINTS, threshold=20, points=5),),
            )
            save_scoring(session, ana, doubled)
        fantasy = numbers(him, league_id=ana.league.id)
        assert fantasy["expected"] == after["expected"]
        assert fantasy["fantasy_points"]["so_far"] == (20 + 55) / 2
        assert fantasy["fantasy_points"]["expected"] == pytest.approx(
            (20 * older + 55 + 18 * 4) / (older + 1 + 4)
        )
        with Session(engine) as session, session.begin():
            cats = ScoringRules(
                scoring_type=ScoringType.CATEGORIES,
                categories=(CategoryRule(name="PTS", stat=Stat.POINTS),),
            )
            save_scoring(session, ana, cats)
        assert numbers(him, league_id=ana.league.id)["fantasy_points"] is None
        for league in (ben.league.id, uuid4()):  # someone else's looks the same as none
            asked = client.get(f"/v1/players/{him}/numbers", headers=ana.headers(),
                               params={"league_id": str(league)})  # fmt: skip
            assert asked.status_code == 404
        # One ESPN doesn't project is taken to be like the least of those it does who have played.
        assert numbers(unprojected)["expected"]["points"] == pytest.approx(
            (10 * older + 25 + 2 * 4) / (older + 1 + 4)
        )
    finally:
        with Session(engine) as session, session.begin():
            session.execute(
                delete(PlayerGameStatRow).where(
                    PlayerGameStatRow.player_id.in_([*two_players, star, bench])
                )
            )
            session.execute(
                delete(ProjectionSnapshotRow).where(ProjectionSnapshotRow.id == snapshot)
            )
            session.execute(delete(PlayerRow).where(PlayerRow.id.in_([star, bench, ghost])))


def test_a_take_must_be_complete(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, _ = people
    assert put(client, ana, uuid4(), body(uuid4())).status_code == 404  # no such player
    for wrong in (
        {"direction": "up"},
        {"horizon_days": 10},
        {"horizon_days": "season"},
        {"season": 2027},  # the server says which
        {"conviction": 0},
        {"conviction": 6},
        {"text": "   "},
        {"text": "x" * 1001},
        {"text": "two\nlines"},
        {"text": "a \x00 byte"},
        {"text": "half an emoji \ud83d"},
        {"created_at": "2026-11-01T00:00:00Z"},  # the server says when, so no take is backdated
    ):
        got = put(client, ana, uuid4(), body(two_players[0], **wrong))
        assert got.status_code == 422, wrong
        assert "input" not in got.json()["detail"][0]  # what was sent isn't repeated
    assert listed(client, ana) == []


def test_the_database_refuses_an_edit_or_a_delete_but_deleting_the_user_takes_them_along(
    engine: Engine, client: TestClient, people: tuple[Person, Person],
    two_players: tuple[UUID, UUID],
) -> None:  # fmt: skip
    ana, _ = people
    first = uuid4()
    put(client, ana, first, body(two_players[0]))
    put(client, ana, uuid4(), body(two_players[0], supersedes_id=first))
    for statement in (
        "update takes set text = 'I knew it' where id = :id",
        "update takes set conviction = 5 where id = :id",
        "update takes set created_at = now() where id = :id",
        "delete from takes where id = :id",
    ):
        with engine.connect() as connection, pytest.raises(DBAPIError, match="never edited"):
            connection.execute(text(statement), {"id": first})
    with Session(engine) as session, session.begin():
        session.execute(delete(UserRow).where(UserRow.id == ana.user.id))
    with Session(engine) as session:
        left = select(func.count()).select_from(TakeRow).where(TakeRow.user_id == ana.user.id)
        assert session.scalar(left) == 0


def test_takes_follow_a_player_who_turns_out_to_be_another(
    engine: Engine, client: TestClient, people: tuple[Person, Person],
    two_players: tuple[UUID, UUID],
) -> None:  # fmt: skip
    ana, _ = people
    provisional, real = two_players
    first, second = uuid4(), uuid4()
    original = body(provisional)
    put(client, ana, first, original)
    put(client, ana, second, body(provisional, conviction=2, supersedes_id=first))
    with Session(engine) as session, session.begin():
        key = PlayerKey(source=IdSource.SLEEPER, external_id=uuid4().hex)
        players.merge(session, provisional, real, key=key, method="override")
    newest, oldest = listed(client, ana)
    assert {newest["player_id"], oldest["player_id"]} == {str(real)}
    assert {newest["player_name"], oldest["player_name"]} == {"Player Two"}
    assert newest["supersedes_id"] == oldest["id"]
    # The app retries a save whose answer it never got, still naming the old player record.
    assert put(client, ana, first, original).json() == oldest
    assert put(client, ana, uuid4(), original).status_code == 404  # but a new one can't
    assert len(listed(client, ana)) == 2


def test_a_take_saved_while_its_player_is_merged_is_never_lost(
    engine: Engine, client: TestClient, people: tuple[Person, Person],
    two_players: tuple[UUID, UUID],
) -> None:  # fmt: skip
    """Whichever comes first, the other waits for it: the merge moves a take being saved, and a
    take that comes during the merge is told there's no such player."""
    ana, _ = people
    provisional, real = two_players
    key = PlayerKey(source=IdSource.SLEEPER, external_id=uuid4().hex)
    take = Take(
        user_id=ana.user.id,
        player_id=provisional,
        created_at=utc_now(),
        direction=Direction.BEAT,
        horizon=Horizon.DAYS_7,
        conviction=3,
        text="x",
    )

    def merge(then: Callable[[], None] = lambda: None) -> None:
        with Session(engine) as session, session.begin():
            players.merge(session, provisional, real, key=key, method="override")
            then()

    with ThreadPoolExecutor(1) as pool:
        with Session(engine) as session, session.begin():
            takes.save(session, take)
            merging = pool.submit(merge)
            wait_for_a_blocked_query(engine)
        merging.result(timeout=10)
        assert [t["player_id"] for t in listed(client, ana)] == [str(real)]

        with Session(engine) as session, session.begin():
            session.add(PlayerRow(id=provisional, full_name="Player One", positions=["PG"]))
        saving = []

        def save_meanwhile() -> None:
            saving.append(pool.submit(put, client, ana, uuid4(), body(provisional)))
            wait_for_a_blocked_query(engine)

        merge(then=save_meanwhile)
        assert saving[0].result(timeout=10).status_code == 404
    assert len(listed(client, ana)) == 1


def wait_for_a_blocked_query(engine: Engine) -> None:
    """Until some query in this database waits for a lock another transaction holds."""
    blocked = text(
        "select count(*) from pg_stat_activity "
        "where datname = current_database() and cardinality(pg_blocking_pids(pid)) > 0"
    )
    for _ in range(200):
        with engine.connect() as connection:
            if connection.execute(blocked).scalar_one():
                return
        time.sleep(0.02)
    pytest.fail("nothing waited")


def test_a_take_is_committed_before_the_answer_goes_out(
    engine: Engine, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    """A 200 means it's saved: a commit that fails afterwards couldn't take the answer back."""
    ana, _ = people
    app = make_client(engine).app
    saved_when_answered = []

    async def watched(scope: Scope, receive: Receive, send: Send) -> None:
        async def watch(message: Message) -> None:
            if message["type"] == "http.response.start":
                with Session(engine) as other:  # sees only what is committed
                    mine = select(func.count()).where(TakeRow.user_id == ana.user.id)
                    saved_when_answered.append(other.scalar(mine))
            await send(message)

        await app(scope, receive, watch)

    with TestClient(watched) as client:
        assert put(client, ana, uuid4(), body(two_players[0])).status_code == 200
    assert saved_when_answered == [1]


def test_a_database_error_never_repeats_what_the_take_says(engine: Engine) -> None:
    """The web server logs an error nobody caught, and takes are private."""
    take = Take(user_id=uuid4(), player_id=uuid4(), created_at=utc_now(), text="Private words",
                direction=Direction.BEAT, horizon=Horizon.DAYS_7, conviction=3)  # fmt: skip
    row = TakeRow(
        id=take.id,
        user_id=take.user_id,
        player_id=take.player_id,
        text=take.text,
        created_at=take.created_at,
        direction="beat",
        horizon_days=7,
        conviction=3,
    )
    with Session(engine) as session:
        session.add(row)
        with pytest.raises(IntegrityError) as failed:
            session.flush()
    assert "Private words" not in str(failed.value)
