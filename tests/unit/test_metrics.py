"""The summary numbers (evaluation/metrics.py): counts, averages, the seeded interval, Brier
buckets and the second result's inconclusive flag. Grades are built directly, so every expected
number is plain arithmetic written in a comment. All leagues and calls are made up."""

import random
from datetime import UTC, datetime
from uuid import UUID

import pytest

from fantasy_helper.domain.recommendations import CallType
from fantasy_helper.evaluation.metrics import (
    BUCKET_EDGES,
    CallGrade,
    Reason,
    Result,
    SavedCall,
    Status,
    bootstrap_interval,
    summarize,
)

T = datetime(2026, 11, 10, tzinfo=UTC)


def scored(v: float) -> Result:
    return Result(Status.SCORED, None, v)


def cant(reason: Reason = Reason.MISSING_BOX) -> Result:
    return Result(Status.CANT_GRADE, reason)


def make(
    league: int, week: int, lift: Result, *, differ: bool | None = True, p: float = 0.6,
    conf: Result | None = None, lift_all: Result | None = None, conf_all: Result | None = None,
    call_type: str = "stream", closed: bool = True,
) -> CallGrade:  # fmt: skip
    call = SavedCall(
        UUID(int=random.getrandbits(64)),
        UUID(int=league),
        call_type,
        "k",
        T,
        T,
        p,
        None,
        None,
        None,
        None,
    )
    c = conf or scored(1.0)
    return CallGrade(call, week, closed, differ, (), (), lift, c, lift_all or lift, conf_all or c)


def spread(values: list[float], weeks: int = 5) -> list[CallGrade]:
    """One grade per value, placed round-robin into `weeks` league-weeks."""
    return [make(1, i % weeks, scored(v)) for i, v in enumerate(values)]


def test_nothing_graded_is_all_zero_and_incomplete() -> None:
    s = summarize(CallType.STREAM, [], 0)
    assert (s.headline, s.main.lift.scored, s.main.average_all.value, s.incomplete) == (
        0, 0, None, True
    )  # fmt: skip
    assert s.second is None
    assert s.main.brier.value is None


@pytest.mark.parametrize(
    ("n", "weeks", "incomplete"), [(19, 5, True), (20, 5, False), (20, 4, True)]
)
def test_incomplete_needs_twenty_differing_scored_calls_in_five_league_weeks(
    n: int, weeks: int, incomplete: bool
) -> None:
    s = summarize(CallType.STREAM, spread([1.0] * n, weeks), 0)
    assert s.incomplete is incomplete


def test_matching_choices_dont_count_toward_complete() -> None:
    grades = spread([1.0] * 20) + [make(2, i, scored(0.0), differ=False) for i in range(30)]
    s = summarize(CallType.STREAM, grades, 0)
    assert s.main.average_differ is not None
    assert s.main.average_differ.n == 20
    assert not s.incomplete
    only_same = [make(1, i % 5, scored(0.0), differ=False) for i in range(40)]
    assert summarize(CallType.STREAM, only_same, 0).incomplete


def test_odds_need_twenty_headline_calls_not_five_league_weeks() -> None:
    def odds(n: int) -> list[CallGrade]:
        return [make(1, 0, scored(0.1), differ=None, call_type="matchup_odds") for _ in range(n)]

    assert summarize(CallType.MATCHUP_ODDS, odds(19), 0).incomplete
    assert not summarize(CallType.MATCHUP_ODDS, odds(20), 0).incomplete


def test_counts_and_the_share_that_differ() -> None:
    grades = [
        make(1, 1, scored(2.0)),  # differs, scored
        make(1, 1, scored(0.0), differ=False),  # same
        make(1, 2, cant(), differ=True),  # differs, lift not scored
        make(1, 2, Result(Status.WAITING, Reason.WINDOW_OPEN), differ=True, closed=False),
        make(1, 3, cant(Reason.UNREADABLE), differ=None),  # choices unknown
    ]
    s = summarize(CallType.STREAM, grades, 3)
    assert (s.headline, s.repeats) == (5, 3)
    assert (s.main.lift.scored, s.main.lift.waiting) == (2, 1)
    assert dict(s.main.lift.cant) == {Reason.MISSING_BOX.value: 1, Reason.UNREADABLE.value: 1}
    assert s.main.lift.league_weeks == 1
    # closed with both choices known: calls 1, 2, 3 -> 3 known, 2 differ.
    assert (s.differ_known, s.differ_count) == (3, 2)
    assert s.main.differ_ungraded == 1  # the closed, differing call whose lift isn't scored


def test_averages_all_and_differing_only() -> None:
    # lifts 4 (differs), 2 (differs), 0 (same): all = 6/3 = 2, differing = 6/2 = 3.
    grades = [
        make(1, 1, scored(4.0)), make(1, 2, scored(2.0)), make(1, 3, scored(0.0), differ=False)
    ]  # fmt: skip
    s = summarize(CallType.STREAM, grades, 0)
    assert s.main.average_all.value == pytest.approx(2.0)
    assert s.main.average_differ is not None
    assert s.main.average_differ.value == pytest.approx(3.0)
    assert s.main.average_all.interval is None  # three league-weeks: no interval


def test_brier_value_and_the_bucket_edges_go_to_the_upper_bucket() -> None:
    # Confidences exactly on the edges 0.2, 0.4, 0.6, 0.8 plus 0.0 and 1.0, repeated to reach 20.
    ps = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0] * 4  # 24 results
    grades = [make(1, i % 5, scored(1.0), p=p, conf=scored(1.0)) for i, p in enumerate(ps)]
    b = summarize(CallType.STREAM, grades, 0).main.brier
    # (p - 1)^2 per edge: 1, .64, .36, .16, .04, 0 = 2.2; four times over 24 results = 8.8/24.
    assert b.n == 24
    assert b.value == pytest.approx(8.8 / 24)
    assert b.buckets is not None
    # [0,.2): the 0.0s (4). [.2,.4): the 0.2s (4). [.4,.6): 0.4s. [.6,.8): 0.6s. [.8,1]: 0.8, 1.0.
    assert [x.n for x in b.buckets] == [4, 4, 4, 4, 8]
    assert (b.buckets[0].low, b.buckets[-1].high) == (0.0, 1.0)
    assert BUCKET_EDGES == (0.2, 0.4, 0.6, 0.8)


def test_buckets_appear_at_twenty_results_not_nineteen() -> None:
    def brier(n: int):  # type: ignore[no-untyped-def]
        g = [make(1, i % 5, scored(1.0), p=0.7) for i in range(n)]
        return summarize(CallType.STREAM, g, 0).main.brier

    assert brier(19).buckets is None
    assert brier(19).value == pytest.approx(0.09)
    assert brier(20).buckets is not None


def test_an_empty_bucket_has_no_averages() -> None:
    g = [make(1, i % 5, scored(1.0), p=0.7) for i in range(20)]
    b = summarize(CallType.STREAM, g, 0).main.brier
    assert b.buckets is not None
    assert (b.buckets[0].n, b.buckets[0].mean_y) == (0, None)
    assert b.buckets[3].mean_confidence == pytest.approx(0.7)


# ------------------------------------------------------------------------------ interval


def sorted_resample_averages(groups: dict[tuple[str, int], list[float]]) -> list[float]:
    """The ADR's recipe written out separately: Random(0), resample whole league-weeks, sorted."""
    keys = sorted(groups)
    rng = random.Random(0)  # noqa: S311
    out = []
    for _ in range(10_000):
        picks = rng.choices(keys, k=len(keys))
        vals = [v for k in picks for v in groups[k]]
        out.append(sum(vals) / len(vals))
    out.sort()
    return out


def reference_interval(groups: dict[tuple[str, int], list[float]]) -> tuple[float, float]:
    # The 250th and the 9,750th, counting from 1, are indexes 249 and 9749.
    out = sorted_resample_averages(groups)
    return out[249], out[9749]


GROUPS = {
    ("a", 1): [1.0, 3.0, 5.0], ("a", 2): [10.0], ("b", 1): [-4.0, 2.0],
    ("b", 2): [0.0], ("c", 7): [7.0, 8.0, 9.0, 1.0],
}  # fmt: skip


def test_the_interval_matches_an_independent_calculation_with_uneven_league_weeks() -> None:
    # Pooled over calls (not averaged per league-week), sorted league-weeks, Random(0).
    assert bootstrap_interval(GROUPS) == reference_interval(GROUPS)


def test_the_interval_ends_are_exactly_the_250th_and_the_9750th_value() -> None:
    # Twelve league-weeks of 2 to 6 made-up values give nearly no tied averages, so an index one
    # off at either end lands on a different number (checked below, not assumed).
    rng = random.Random(5)  # noqa: S311
    groups = {("l", w): [rng.gauss(0.5, 5) for _ in range(rng.randint(2, 6))] for w in range(12)}
    out = sorted_resample_averages(groups)
    for index in (248, 249, 250, 9748, 9749, 9750):
        assert out[index] - out[index - 1] > 1e-6
        assert out[index + 1] - out[index] > 1e-6
    # The two sums add in a different order, so their last digit can differ. 1e-9 allows that, and
    # is far smaller than the gaps above.
    assert bootstrap_interval(groups) == pytest.approx((out[249], out[9749]), abs=1e-9)
    # The reviewer's independent figures for this data: upper end 4.0981031 (not 4.0996174).
    low, high = bootstrap_interval(groups) or (None, None)
    assert high == pytest.approx(4.0981031, abs=1e-6)
    assert low == pytest.approx(out[249])


def test_the_interval_is_the_same_whatever_order_the_groups_arrive() -> None:
    shuffled = dict(reversed(list(GROUPS.items())))
    assert bootstrap_interval(shuffled) == bootstrap_interval(GROUPS)


def test_the_interval_weighs_a_league_week_by_its_size() -> None:
    # Two league-weeks per resample entry; the average pools calls, it doesn't average averages.
    # With one big league-week at 100 (20 calls) and four at 0 (1 call each), any draw that
    # picks the big one at least once averages well above the mean of means.
    groups = {("a", i): [0.0] for i in range(4)} | {("z", 0): [100.0] * 20}
    low, high = bootstrap_interval(groups) or (None, None)
    assert low is not None
    assert high is not None
    assert high > 90  # draws full of the big week
    assert low == 0.0  # draws that never pick it


def test_fewer_than_five_league_weeks_has_no_interval() -> None:
    assert bootstrap_interval({("a", i): [1.0] for i in range(4)}) is None
    assert bootstrap_interval({("a", i): [1.0] for i in range(5)}) is not None


def test_a_constant_has_a_zero_width_interval() -> None:
    assert bootstrap_interval({("a", i): [2.0] for i in range(5)}) == (2.0, 2.0)


def test_the_summary_interval_uses_the_main_result_only() -> None:
    s = summarize(CallType.STREAM, spread([1.0, 2.0, 3.0, 4.0, 5.0, 6.0]), 0)
    assert s.main.average_all.interval is not None
    assert s.main.average_all.league_weeks == 5


# ------------------------------------------------------------------------ second result


def test_the_second_result_shows_only_when_it_adds_something() -> None:
    plain = summarize(CallType.STREAM, spread([1.0, 2.0]), 0)
    assert plain.second is None
    gained = make(1, 1, cant(), lift_all=scored(-5.0), conf_all=scored(0.0))
    s = summarize(CallType.STREAM, [make(1, 1, scored(3.0)), gained], 0)
    assert s.second is not None
    assert s.second.lift.scored == 2
    assert s.main.lift.scored == 1


def test_inconclusive_when_the_second_result_changes_sign() -> None:
    # Main average +3 from one call; the second adds a call at -9: (3 - 9) / 2 = -3. Signs differ.
    flip = [make(1, 1, scored(3.0)), make(1, 2, cant(), lift_all=scored(-9.0))]
    s = summarize(CallType.STREAM, flip, 0)
    assert s.inconclusive_all
    assert s.inconclusive_differ
    # Second adds +1: (3 + 1) / 2 = +2. Same sign: conclusive.
    same = [make(1, 1, scored(3.0)), make(1, 2, cant(), lift_all=scored(1.0))]
    t = summarize(CallType.STREAM, same, 0)
    assert not t.inconclusive_all
    assert not t.inconclusive_differ


def test_inconclusive_zero_against_positive_counts_as_different() -> None:
    # Main average 0, second (0 + 2) / 2 = +1: 0 versus positive is a different sign.
    g = [make(1, 1, scored(0.0)), make(1, 2, cant(), lift_all=scored(2.0))]
    assert summarize(CallType.STREAM, g, 0).inconclusive_all


# NEW. Every pair of signs, by hand: one main call at `m`; the second result adds a call at `x`,
# so the second average is (m + x) / 2. Inconclusive exactly when the signs (+, 0, -) differ.
@pytest.mark.parametrize(
    ("m", "x", "flips"),
    [
        (3.0, -9.0, True),  # (3 - 9) / 2 = -3: + to -
        (3.0, -3.0, True),  # (3 - 3) / 2 = 0: + to 0
        (0.0, 2.0, True),  # (0 + 2) / 2 = +1: 0 to +
        (0.0, -2.0, True),  # (0 - 2) / 2 = -1: 0 to -
        (-3.0, 9.0, True),  # (-3 + 9) / 2 = +3: - to +
        (-3.0, 3.0, True),  # (-3 + 3) / 2 = 0: - to 0
        (3.0, 1.0, False),  # (3 + 1) / 2 = +2: + to +
        (0.0, 0.0, False),  # 0 to 0
        (-3.0, -1.0, False),  # (-3 - 1) / 2 = -2: - to -
    ],
)
def test_inconclusive_for_every_pair_of_signs(m: float, x: float, flips: bool) -> None:
    g = [make(1, 1, scored(m)), make(1, 2, cant(), lift_all=scored(x))]
    s = summarize(CallType.STREAM, g, 0)
    assert s.inconclusive_all is flips
    assert s.inconclusive_differ is flips


def test_inconclusive_needs_both_averages() -> None:
    # No main lift scored at all: nothing to compare against.
    g = [make(1, 1, cant(), lift_all=scored(2.0))]
    s = summarize(CallType.STREAM, g, 0)
    assert s.second is not None
    assert not s.inconclusive_all


def test_differing_and_overall_inconclusive_can_disagree() -> None:
    # Main: differing call +4, matching call -2 -> all = +1, differing = +4.
    # Second adds a differing call at -10: all = (4 - 2 - 10)/3 < 0, differing = (4 - 10)/2 < 0.
    # Make only the overall flip: second adds a matching call at -9 (all = (4-2-9)/3 < 0).
    g = [
        make(1, 1, scored(4.0)), make(1, 2, scored(-2.0), differ=False),
        make(1, 3, cant(), differ=False, lift_all=scored(-9.0)),
    ]  # fmt: skip
    s = summarize(CallType.STREAM, g, 0)
    assert s.inconclusive_all
    assert not s.inconclusive_differ


def test_odds_never_show_a_second_result() -> None:
    g = [make(1, 1, cant(), differ=None, lift_all=scored(0.1), call_type="matchup_odds")]
    assert summarize(CallType.MATCHUP_ODDS, g, 0).second is None


def test_warnings_count_mismatches_and_wrong_periods() -> None:
    g = [
        make(1, 1, cant(Reason.REPLAY_MISMATCH), conf=cant(Reason.REPLAY_MISMATCH)),
        make(1, 2, cant(Reason.WRONG_PERIODS), conf=cant(Reason.WRONG_PERIODS)),
    ]
    s = summarize(CallType.LOCK_OR_PASS, g, 0)
    assert (s.replay_mismatches, s.wrong_periods) == (1, 1)
