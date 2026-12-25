"""Reading ESPN's news feed, and what the phone hears about it (ADR 0058)."""

from datetime import UTC

import pytest

from fantasy_helper.adapters.espn import mapper
from fantasy_helper.adapters.redaction import redact_news
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.pipeline.fixtures import NEWS_FIXTURE, NEWS_PLAYER
from fantasy_helper.pipeline.news import NewsResult, news_problems
from tests.contract.conftest import recorded


def test_only_the_notes_are_read_from_a_recorded_feed() -> None:
    data = recorded(NEWS_FIXTURE)
    kinds = [item["type"] for item in data["feed"]]
    assert {"Rotowire", "Media", "Story"} == set(kinds)
    notes = mapper.map_news(data)
    assert len(notes) == kinds.count("Rotowire")
    assert {n.player.external_id for n in notes} == {NEWS_PLAYER}
    assert all(n.body and n.published_at.tzinfo is not None for n in notes)


def test_the_player_list_says_when_the_newest_note_was_published() -> None:
    dates = mapper.map_news_dates(recorded("espn_public/players_projections.json"))
    assert NEWS_PLAYER in dates
    assert all(at.tzinfo is UTC and at.microsecond == 0 for at in dates.values())
    assert mapper.map_news_dates({"players": [{"player": {"id": 1}}]}) == {}


@pytest.mark.parametrize(
    "data", [None, [], {}, {"feed": None}, {"feed": [{"type": "Rotowire", "id": 1}]}]
)
def test_an_answer_in_a_new_shape_is_refused(data: object) -> None:
    with pytest.raises(mapper.EspnMappingError):
        mapper.map_news(data)


def test_a_recorded_feed_holds_no_words_or_links() -> None:
    clean = redact_news({"resultsCount": 1, "feed": [
        {"id": 1, "type": "Rotowire", "playerId": 2, "published": "x", "headline": "He is out.",
         "story": "Ankle.", "links": {"web": "https://example.com"}, "byline": "Someone"},
    ]})  # fmt: skip
    assert clean["feed"] == [
        {"id": 1, "type": "Rotowire", "playerId": 2, "published": "x",
         "headline": "headline, 10 characters", "story": "story, 6 characters"},
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("result", "line"),
    [
        (None, None),
        (NewsResult(due=3, fetched=3), None),
        (NewsResult(due=5, fetched=3), "player news is missing for 2 players (time ran out); "),
        (
            NewsResult(due=5, fetched=4, failed=1, failure=FailureKind.NETWORK),
            "player news is missing for 1 player (couldn't connect); ",
        ),
        (
            NewsResult(failure=FailureKind.DATABASE),
            "player news is missing (the database was unreachable); ",
        ),
    ],
)
def test_the_phone_hears_only_when_news_is_missing(
    result: NewsResult | None, line: str | None
) -> None:
    expected = [] if line is None else [f"{line}the next run tries again"]
    assert news_problems(result) == expected
