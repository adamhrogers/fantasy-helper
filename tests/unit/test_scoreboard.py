"""The scoreboard's rules (ADR 0075), each with numbers worked out by hand."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from fantasy_helper.evaluation.scoreboard import (
    Add,
    Game,
    NoVerdict,
    Swap,
    TakeScore,
    TakeWindow,
    Verdict,
    Whose,
    Why,
    count_once,
    line,
    score_add,
    score_take,
    tally,
)

LEAGUE = uuid4()
A, B, C = uuid4(), uuid4(), uuid4()
MOVE = datetime(2026, 12, 1, 15, tzinfo=UTC)  # a Tuesday, 10 AM Eastern: the 7 days end Dec 7
DEC_7 = date(2026, 12, 7)
LATER = datetime(2026, 12, 20, 15, tzinfo=UTC)


def g(day: int, points: float | None, hour: int = 0) -> Game:
    """A game on that December evening (7 PM Eastern, so the next day in UTC). None: sat out."""
    tip = datetime(2026, 12, day, 0, tzinfo=UTC) + timedelta(days=1, hours=hour)
    return Game(tip, points is not None, points or 0.0)


def add(**changes: object) -> Add:
    base: dict[str, object] = {
        "whose": Whose.YOU, "league_id": LEAGUE, "start": MOVE, "swap": Swap(A, B), "other": None,
    }  # fmt: skip
    return Add(**(base | changes))  # type: ignore[arg-type]


GAMES = {
    A: [g(1, 20), g(4, None), g(7, 30), g(8, 40), g(10, 10)],
    B: [g(2, 10), g(5, 5), g(9, 15)],
    C: [g(3, 8)],
}


def test_seven_days_add_up_and_a_missed_game_is_zero() -> None:
    s = score_add(add(), GAMES, LATER, DEC_7)
    assert s.week.value == (20 + 0 + 30) - (10 + 5)  # Dec 8 is the eighth day
    assert s.since.value == pytest.approx((20 + 30 + 40 + 10) / 4 - (10 + 5 + 15) / 3)


def test_a_game_that_tipped_before_the_move_never_counts() -> None:
    late = add(start=g(1, 0).tip + timedelta(minutes=5))  # still Dec 1 in the East
    s = score_add(late, GAMES, LATER, DEC_7)
    assert s.week.value == 30 - 15


def test_lock_in_is_points_a_game_and_needs_a_game_by_both() -> None:
    s = score_add(add(lock_in=True), GAMES, LATER, DEC_7)
    assert s.week.value == 25 - 7.5
    nobody = score_add(add(lock_in=True), GAMES | {B: [g(2, None)]}, LATER, DEC_7)
    assert (nobody.week.value, nobody.week.why) == (None, Why.NO_GAME)


def test_the_seven_days_settle_at_eight_with_box_scores_or_two_days_later() -> None:
    eight = datetime(2026, 12, 8, 13, tzinfo=UTC)
    before = score_add(add(), GAMES, eight - timedelta(seconds=1), DEC_7)
    assert before.week.why is Why.OPEN
    assert score_add(add(), GAMES, eight, date(2026, 12, 6)).week.why is Why.OPEN
    assert score_add(add(), GAMES, eight, DEC_7).week.value == 35
    assert score_add(add(), GAMES, eight + timedelta(hours=48), None).week.value == 35


def test_since_needs_three_games_by_each() -> None:
    s = score_add(add(swap=Swap(A, C)), GAMES, LATER, DEC_7)
    assert (s.week.value, s.since.why) == (42, Why.FEW_GAMES)


def test_standing_pat_is_zero_and_an_add_without_a_drop_has_only_the_week() -> None:
    pat = score_add(add(swap=Swap(None, None), other=Swap(A, B)), GAMES, LATER, DEC_7)
    assert (pat.week.value, pat.since.value) == (0, 0)
    assert pat.other_week is not None
    assert pat.other_week.value == 35
    pick = score_add(add(swap=Swap(A, None), other=Swap(C, None)), GAMES, LATER, DEC_7)
    assert (pick.week.value, pick.since.why) == (50, Why.NO_SINCE)
    board = line([pat, pick], since=False)
    assert (board.mean.value, board.mean.n) == (25, 2)
    assert board.other is not None
    assert board.lead is not None
    assert board.other.value == (35 + 8) / 2
    assert (board.lead.value, board.lead.ahead) == ((-35 + 42) / 2, 1)
    assert board.mean.early


def test_what_isnt_scored_is_counted() -> None:
    scores = [score_add(add(), GAMES, MOVE, None), score_add(add(), GAMES, LATER, DEC_7)]
    board = line(scores, since=False)
    assert (board.mean.n, board.missing) == (1, {Why.OPEN: 1})


def test_the_same_swap_counts_once_from_its_first_time() -> None:
    first, again = add(), add(start=MOVE + timedelta(days=30))
    other_drop = add(swap=Swap(A, C))
    other_league = add(league_id=uuid4())
    kept, repeats = count_once([again, first, other_drop, other_league])
    assert repeats == 1
    assert again not in kept
    assert first in kept


def test_carters_pick_counts_again_after_seven_days() -> None:
    def pick(day: int) -> Add:
        start = MOVE + timedelta(days=day)
        return add(whose=Whose.CARTER_DAILY, start=start, swap=Swap(A, None))

    kept, repeats = count_once([pick(d) for d in (0, 1, 6, 7, 8, 14)])
    assert [(k.start - MOVE).days for k in kept] == [0, 7, 14]
    assert repeats == 3


def test_standing_pat_on_other_players_is_another_call() -> None:
    def pat(*about: UUID) -> Add:
        return add(whose=Whose.CARTER_CHAT, swap=Swap(None, None), about=frozenset(about))

    kept, repeats = count_once([pat(A, B), pat(A, C), pat(B, A)])
    assert (len(kept), repeats) == (2, 1)


# ------------------------------------------------------------------------------- takes

SEASON = TakeWindow(MOVE, datetime(2027, 4, 12, tzinfo=UTC), short=False)


def take(points: list[float], sign: int | None = 1, now: datetime = LATER, short: bool = False,
         expected: float = 20.0) -> TakeScore:  # fmt: skip
    window = TakeWindow(MOVE, MOVE + timedelta(days=7), True) if short else SEASON
    games = {A: [g(i + 1, p) for i, p in enumerate(points)]}
    return score_take(A, sign, window, {A: expected}, frozenset(), games, now, now.date())


@pytest.mark.parametrize(
    ("average", "sign", "result"),
    [
        (21.5, 1, Verdict.RIGHT),
        (21.0, 1, Verdict.EXPECTED),  # exactly 1 point isn't more than 1
        (19.0, 1, Verdict.EXPECTED),
        (18.5, 1, Verdict.WRONG),
        (18.5, -1, Verdict.RIGHT),
        (21.5, -1, Verdict.WRONG),
    ],
)
def test_a_take_is_right_by_more_than_a_point_its_own_way(
    average: float, sign: int, result: Verdict
) -> None:
    s = take([average] * 5, sign)
    assert (s.verdict, s.actual, s.expected, s.over) == (result, average, 20.0, False)


def test_a_take_needs_games_and_a_direction() -> None:
    assert take([30.0] * 4).why is NoVerdict.EARLY
    after = datetime(2027, 5, 1, tzinfo=UTC)
    assert take([30.0] * 4, now=after).why is NoVerdict.FEW_GAMES
    assert take([30.0] * 3, short=True).verdict is Verdict.RIGHT
    assert take([30.0] * 2, short=True).why is NoVerdict.FEW_GAMES
    assert take([30.0] * 5, sign=None).why is NoVerdict.NO_DIRECTION


def test_only_games_he_played_inside_the_take_count() -> None:
    games = {A: [Game(MOVE - timedelta(hours=1), True, 99.0), *(g(d, 30) for d in (1, 2, 3)),
                 g(4, None), g(9, 99)]}  # fmt: skip
    window = TakeWindow(MOVE, MOVE + timedelta(days=7), True)
    s = score_take(A, 1, window, {A: 20.0}, frozenset(), games, LATER, DEC_7)
    assert (s.actual, s.games, s.over) == (30, 3, True)


def test_the_luck_check_is_how_often_anyone_would_have_been_right() -> None:
    others: list[UUID] = [uuid4() for _ in range(4)]
    points = (
        30.0,
        20.5,
        10.0,
        30.0,
    )  # right, expected, wrong, and one not judged
    games = {p: [g(d, x) for d in range(1, 6)] for p, x in zip(others, points, strict=True)}
    games[A] = [g(d, 25) for d in range(1, 6)]
    judged = frozenset({A, *others[:3]})
    s = score_take(A, 1, SEASON, dict.fromkeys(games, 20.0), judged, games, LATER, DEC_7)
    assert s.luck == 2 / 4  # him and the first
    total = tally([s, take([30.0] * 2)])
    assert (total.n, total.luck, total.counts[Verdict.RIGHT]) == (1, 0.5, 1)


def test_a_take_isnt_final_until_its_last_day_is_loaded() -> None:
    window = TakeWindow(MOVE, MOVE + timedelta(days=7), True)  # ends Dec 8, 10 AM Eastern
    games = {A: [g(1, 30), g(3, 30)]}

    def final(now: datetime, through: date) -> NoVerdict | None:
        return score_take(A, 1, window, {A: 20.0}, frozenset(), games, now, through).why

    dec_9 = datetime(2026, 12, 9, 13, tzinfo=UTC)
    assert final(window.end + timedelta(hours=1), date(2026, 12, 8)) is NoVerdict.EARLY
    assert final(dec_9, DEC_7) is NoVerdict.EARLY
    assert final(dec_9, date(2026, 12, 8)) is NoVerdict.FEW_GAMES
