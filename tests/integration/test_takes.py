"""Takes against Postgres: saved, replaced and listed by their owner only, and never edited
(ADR 0013). The API is called the way the app calls it."""

import json
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from starlette.types import Message, Receive, Scope, Send

from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.records import PlayerKey
from fantasy_helper.domain.takes import Direction, Horizon, Take
from fantasy_helper.storage.repositories import players, takes
from fantasy_helper.storage.tables import PlayerRow, TakeRow, UserRow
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


def test_a_take_must_be_complete_and_gradable(
    client: TestClient, people: tuple[Person, Person], two_players: tuple[UUID, UUID]
) -> None:
    ana, _ = people
    assert put(client, ana, uuid4(), body(uuid4())).status_code == 404  # no such player
    for wrong in (
        {"direction": "up"},
        {"horizon_days": 10},
        {"conviction": 0},
        {"conviction": 6},
        {"text": "   "},
        {"text": "x" * 281},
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
