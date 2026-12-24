"""Lock hints and the daily report's cards, from a hand-built sheet (no database)."""

from datetime import UTC, date, datetime
from html import unescape
from uuid import uuid4

from fantasy_helper.adapters.sleeper import mapper as sleeper
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.recommendations import lock_or_pass_key
from fantasy_helper.domain.reports import Card, CardKind, GameDay, ReportDocument, ReportKind
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.lock_in import decide
from fantasy_helper.facts.lock_in import (
    GameScore,
    LockInSheet,
    ProjectionSource,
    SleeperShows,
    StarterWeek,
    UpcomingGame,
    sleeper_shows,
)
from fantasy_helper.pipeline.daily import open_decisions
from fantasy_helper.pipeline.lock_calls import dedupe_key, lock_or_pass_call
from fantasy_helper.reports.daily import LOCKS_NOTE, lock_in_cards, lock_in_report
from fantasy_helper.reports.html import render
from tests.contract.conftest import recorded

NOW = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)  # Friday, noon ET
TONIGHT = datetime(2026, 11, 7, 1, 0, tzinfo=UTC)  # Friday, 8 p.m. ET
SUNDAY = datetime(2026, 11, 8, 23, 0, tzinfo=UTC)


def game(day: int, points: float, played: bool = True) -> GameScore:
    return GameScore(uuid4(), date(2026, 11, day), points, played)


def upcoming(tip: datetime, mean: float) -> UpcomingGame:
    return UpcomingGame(
        uuid4(), tip, tip.date(), GameDistribution(mean, 0.35 * mean), ProjectionSource.GAME
    )


def starter(name: str, latest: GameScore | None, earlier: tuple[GameScore, ...] = (),
            games: tuple[UpcomingGame, ...] = (), reported: float | None = None,
            closed: bool = False, locked: GameScore | None = None) -> StarterWeek:  # fmt: skip
    return StarterWeek(
        player_id=uuid4(), name=name, team="DEN", slot="UTIL", latest=latest, earlier=earlier,
        upcoming=games, reported_points=reported,
        sleeper_shows=sleeper_shows(reported, latest, earlier), window_closed=closed,
        locked=locked,
    )  # fmt: skip


def sheet(*starters: StarterWeek) -> LockInSheet:
    rules = sleeper.map_rules(recorded("sleeper_points/league.json")).rules
    league = League(user_id=uuid4(), platform=Platform.SLEEPER, external_id="1", season=2027,
                    name="Friends <League>", my_team_external_id="1")  # fmt: skip
    return LockInSheet(
        league=league, rules=rules, settings_version=1, for_date=date(2026, 11, 6), week=3,
        week_start=date(2026, 11, 2), week_end=date(2026, 11, 8),
        projection_snapshot_ids=(uuid4(),), prior_cv=0.385, starters=starters,
    )  # fmt: skip


def test_what_sleeper_shows_is_classified_for_diagnostics() -> None:
    mon, wed = game(2, 56.5), game(4, 29.5)
    assert sleeper_shows(29.5, wed, (mon,)) is SleeperShows.LATEST
    assert sleeper_shows(56.5, wed, (mon,)) is SleeperShows.EARLIER
    assert sleeper_shows(31.0, wed, (mon,)) is SleeperShows.NO_MATCH  # the stat feeds differ
    assert sleeper_shows(31.0, wed, ()) is SleeperShows.LATEST  # nothing earlier to be locked on
    assert sleeper_shows(None, wed, (mon,)) is SleeperShows.NO_MATCH


def test_every_open_decision_gets_a_card_unless_the_user_said_they_locked_him() -> None:
    wed = game(4, 29.5)
    maybe = starter("Maybe Locked", wed, (game(2, 56.5),), (upcoming(SUNDAY, 30),), reported=56.5)
    sat_out = starter("Sat Out", game(4, 0, played=False), games=(upcoming(TONIGHT, 30),))
    closed = starter("Tipped", game(4, 40), games=(upcoming(SUNDAY, 30),), closed=True)
    done = starter("No Games Left", game(5, 33))
    # Locked in Sleeper but never tapped: still a card (a missed decision costs points).
    assert [s.name for s in open_decisions([maybe, sat_out, closed, done])] == ["Maybe Locked"]

    # Tapped "I locked" (ADR 0034): his week is settled, so he is never asked about again.
    monday = game(2, 56.5)
    tapped = starter("Tapped", wed, (monday,), (upcoming(SUNDAY, 30),), locked=monday)
    assert open_decisions([tapped, maybe]) == [maybe]
    # Not tapping is the pass: nothing about a player who was only left alone changes his card.
    assert open_decisions([starter("Waiting", wed, (monday,), (upcoming(SUNDAY, 30),))])


def test_a_lock_card_carries_what_the_app_sends_back_and_the_recap_lists_who_is_locked() -> None:
    open_one = starter("Big Night", game(4, 52.0), games=(upcoming(SUNDAY, 28),))
    monday = game(2, 56.5)
    tapped = starter("Tapped", game(4, 29.5), (monday,), (upcoming(SUNDAY, 30),), locked=monday)
    s = sheet(open_one, tapped)
    assert open_one.latest is not None
    decision = decide(open_one.latest.points, [g.distribution for g in open_one.upcoming])
    assert decision is not None
    rec = lock_or_pass_call(s, open_one, decision, user_id=s.league.user_id, now=NOW)
    card, recap = lock_in_cards(s, [(open_one, rec)])
    assert card.data["player_id"] == str(open_one.player_id)
    assert card.data["game_id"] == str(open_one.latest.game_id)
    assert "I locked" in recap.body  # says how the app learns locks, and what not tapping means
    assert recap.items == ("Tapped: locked at 56.5",)
    assert recap.title == "Week 3: 1 to decide"
    assert lock_or_pass_key(open_one.player_id, open_one.latest.game_id) == dedupe_key(open_one)


def test_cards_say_what_was_logged_and_when_to_decide() -> None:
    lock = starter("Big Night", game(4, 52.0), games=(upcoming(TONIGHT, 30), upcoming(SUNDAY, 28)))
    maybe = starter("Maybe Locked", game(4, 29.5), (game(2, 56.5),),
                    (upcoming(SUNDAY, 34),), reported=56.5)  # fmt: skip
    quiet = starter("No Games Left", game(5, 33))
    s = sheet(lock, maybe, quiet)
    calls = []
    for st in (lock, maybe):
        assert st.latest is not None
        decision = decide(st.latest.points, [g.distribution for g in st.upcoming])
        assert decision is not None
        calls.append((st, lock_or_pass_call(s, st, decision, user_id=s.league.user_id, now=NOW)))
    assert dedupe_key(lock) == f"lock_or_pass:{lock.player_id}:{lock.latest.game_id}"  # type: ignore[union-attr]

    report = lock_in_report(s, calls, user_id=s.league.user_id, generated_at=NOW)
    first, second, recap = report.cards
    assert report.engine_only
    assert first.kind is CardKind.LOCK_OR_PASS
    assert first.title == "Lock Big Night: 52.0"
    assert first.body == "UTIL · Decide before Fri 8:00 PM ET."
    assert first.items[0] == "His last game (Wed): 52.0 points"
    assert first.items[1].startswith("Waiting is worth ")
    assert first.items[1].endswith(" with 2 games left: Fri ~30.0, Sun ~28.0")
    assert first.recommendation_id == calls[0][1].id
    assert calls[0][1].first_tip_utc == TONIGHT  # the deadline is his next tip-off
    assert "Sleeper" not in second.body  # its numbers don't show locks, so no hint
    assert recap.kind is CardKind.RECAP
    assert recap.body.startswith(LOCKS_NOTE)
    assert recap.items == ("No Games Left",)  # one line per starter with nothing to decide

    page = render([report], title="Daily report", league_names={str(s.league.id): s.league.name})
    assert "Lock Big Night: 52.0" in page
    assert "Friends &lt;League&gt;" in page  # escaped


def test_the_local_page_draws_bullets_as_a_list_and_the_days_first_game() -> None:
    card = Card(
        id="daily-standouts", kind=CardKind.RECAP, title="Last night's top game: A <b>, 61.5",
        body="The best games of Thu Nov 5.", items=("Player A 61.5 (yours)", "Player <B> 55.0"),
    )  # fmt: skip
    old = Card(id="old", kind=CardKind.RECAP, title="Saved before items existed", body="Text.")
    report = ReportDocument(
        user_id=uuid4(), league_id=uuid4(), kind=ReportKind.DAILY, for_date=date(2026, 11, 6),
        generated_at=NOW, cards=(card, old),
    )  # fmt: skip
    games = GameDay(day=date(2026, 11, 6), games=7, first_tip_utc=TONIGHT)
    page = render([report], title="Daily report", league_names={}, games=games)
    assert "<ul><li>Player A 61.5 (yours)</li><li>Player &lt;B&gt; 55.0</li></ul>" in page
    assert page.count("<ul>") == 1  # the old card has no list
    assert "First game on Fri Nov 6: 8:00 PM EST" in page
    pacific = render(
        [report], title="x", league_names={}, games=games, time_zone="America/Los_Angeles"
    )
    assert "First game on Fri Nov 6: 5:00 PM PST" in pacific
    off = render(
        [report], title="x", league_names={}, games=GameDay(day=date(2026, 11, 6), games=0)
    )
    assert "No NBA games on Fri Nov 6." in off
    assert "First game" not in render([report], title="x", league_names={})  # nothing to say


def test_the_local_page_says_whose_words_it_holds() -> None:
    code = ReportDocument(
        user_id=uuid4(), league_id=uuid4(), kind=ReportKind.DAILY, for_date=date(2026, 11, 6),
        generated_at=NOW, cards=(), engine_only=True,
    )  # fmt: skip
    claude = code.model_copy(update={"league_id": uuid4(), "engine_only": False})

    def page(*reports: ReportDocument) -> str:
        return unescape(render(reports, title="Daily report", league_names={}))

    assert "written by code (engine-only)" in page(code, code)
    assert "with Claude's words, every number by code" in page(claude, claude)
    mixed = page(claude, code)
    assert "with Claude's words in 1 of 2 leagues, every number by code" in mixed
    assert "engine-only" not in mixed
