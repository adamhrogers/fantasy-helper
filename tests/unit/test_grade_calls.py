"""Scoring one saved call, by the rules of ADR 0041 (evaluation/metrics.py).

Every expected number is worked out by hand in a comment from the ADR, never read off the code.
Players, games and leagues are made up. The world: a lock-in week ending Sunday 2026-11-15, so a
call's window closes Monday 2026-11-16 08:00 Eastern (13:00 UTC). Opening night is 2026-10-21, so
that week (week 4) is scoring periods 20 to 26.
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

from fantasy_helper.domain.calendar import MatchupCalendar
from fantasy_helper.domain.league import LeagueFormat  # noqa: F401  (documents the world)
from fantasy_helper.domain.recommendations import CallType, ai_key
from fantasy_helper.evaluation.metrics import (
    ENGINE_AGENT_SETUP,
    Box,
    CallContext,
    CallGrade,
    Matchup,
    Reason,
    SavedCall,
    Status,
    grade_call,
    headline_calls,
    saved_week,
    summarize,
)
from fantasy_helper.pipeline.lock_calls import ENGINE_PRODUCER

END = datetime(2026, 11, 16, 13, 0, tzinfo=UTC)
AFTER = END + timedelta(hours=1)
LEAGUE = UUID(int=1)
OTHER_LEAGUE = UUID(int=2)
PLAYER = UUID(int=100)
GAME = UUID(int=200)
D10, D12, D13, D14, D15, D16 = (date(2026, 11, n) for n in (10, 12, 13, 14, 15, 16))
CREATED = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)


def test_the_engine_producer_name_matches_the_pipelines() -> None:
    # evaluation can't import the pipeline, so the name is repeated: this fails if they differ.
    assert ENGINE_PRODUCER.agent_setup == ENGINE_AGENT_SETUP


# ----------------------------------------------------------------------------- builders


def moves(action: str | None, pid: UUID = PLAYER) -> dict[str, object]:
    return {"text": "x", "moves": [{"action": action, "player_id": str(pid)}] if action else []}


def games(*rows: tuple[date, float, float, float]) -> list[dict[str, object]]:
    return [
        {
            "date": day.isoformat(), "tip_utc": f"{day.isoformat()}T23:00:00+00:00",
            "mean": mean, "sd": sd, "play_probability": p, "source": "x",
        }
        for day, mean, sd, p in rows
    ]  # fmt: skip


# Two later games, no spread, always played: V(game 2) = 10, V(game 1) = max(20, 10) = 20.
TWO = ((D12, 20.0, 0.0, 1.0), (D14, 10.0, 0.0, 1.0))


def lock_call(
    claim: str | None = "lock",
    base: str | None = "pass",
    *,
    wait: float = 20.0,
    upcoming: tuple[tuple[date, float, float, float], ...] = TWO,
    league: UUID = LEAGUE,
    detail: dict[str, object] | None = None,
    inputs: object = None,
    key: str | None = None,
    end: datetime = END,
    created: datetime = CREATED,
    confidence: float = 0.7,
) -> SavedCall:
    body: dict[str, object] = {
        "week": 4, "latest_game_date": D10.isoformat(), "value_of_waiting": wait,
        "upcoming": games(*upcoming),
    }  # fmt: skip
    return SavedCall(
        id=UUID(int=abs(hash((league, key, claim, base, wait))) % 10**12),
        league_id=league, call_type="lock_or_pass",
        key=key or f"lock_or_pass:{PLAYER}:{GAME}", created_at=created, window_end=end,
        confidence=confidence, claim=moves(claim), baseline_call=moves(base),
        inputs={"settings_version": 1} if inputs is None else inputs,
        detail=body if detail is None else detail,
    )  # fmt: skip


def bx(day: date, points: float, *, played: bool = True, game: UUID | None = None) -> Box:
    return Box(game or UUID(int=day.toordinal()), day, played, points if played else 0.0)


def world(*boxes: Box, rules: bool = True, players: tuple[UUID, ...] = (PLAYER,)) -> CallContext:
    return CallContext(
        rules_found=rules,
        existing_players=frozenset(players),
        boxes={PLAYER: boxes},
    )


CURRENT = Box(GAME, D10, True, 25.0)


def grade(call: SavedCall, ctx: CallContext, now: datetime = AFTER) -> CallGrade:
    return grade_call(call, ctx, now)


def cant(result_reason: Reason) -> tuple[Status, Reason]:
    return (Status.CANT_GRADE, result_reason)


def kind(r: object) -> tuple[Status, Reason | None]:
    return (r.status, r.reason)  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- lock or pass


def test_lock_locks_early_and_lock_wins() -> None:
    # Game 1: 12 points. V(2) = 10, and 12 >= 10, so the replay locks game 1: waiting = 12.
    # The engine said LOCK (current game 25), the baseline PASS (waiting 12): lift 25 - 12 = 13.
    # Waiting scored no more than the current game (12 <= 25): the LOCK call was right, y = 1.
    g = grade(lock_call(), world(CURRENT, bx(D12, 12.0)))
    assert (g.lift.status, g.lift.value, g.lift.engine, g.lift.other) == (
        Status.SCORED, 13.0, 25.0, 12.0
    )  # fmt: skip
    assert (g.confidence.status, g.confidence.value) == (Status.SCORED, 1.0)
    assert g.differ is True


def test_lock_reaches_the_last_game_and_lock_loses() -> None:
    # Game 1: 8 < V(2) = 10, so go on; the last game always counts: 30. Waiting = 30.
    # LOCK (25) minus PASS (30) = -5. Waiting scored more than 25, so LOCK was wrong: y = 0.
    g = grade(lock_call(), world(CURRENT, bx(D12, 8.0), bx(D14, 30.0)))
    assert (g.lift.value, g.confidence.value) == (-5.0, 0.0)


def test_pass_calls_are_the_mirror_image() -> None:
    # Engine PASS, baseline LOCK. Waiting 30 against current 25: lift = 30 - 25 = +5; waiting
    # scored more, so the PASS call was right: y = 1. With waiting 12: lift = 12 - 25 = -13, y = 0.
    up = grade(lock_call("pass", "lock"), world(CURRENT, bx(D12, 8.0), bx(D14, 30.0)))
    assert (up.lift.value, up.confidence.value) == (5.0, 1.0)
    down = grade(lock_call("pass", "lock"), world(CURRENT, bx(D12, 12.0)))
    assert (down.lift.value, down.confidence.value) == (-13.0, 0.0)


def test_a_score_exactly_equal_to_the_value_of_continuing_locks() -> None:
    # Game 1: exactly 10 = V(2), and the rule is x >= V(2): the replay locks it, waiting = 10.
    # (With `>` it would go on to game 2's 40 and the lift would be 25 - 40 = -15.)
    g = grade(lock_call(), world(CURRENT, bx(D12, 10.0), bx(D14, 40.0)))
    assert g.lift.value == 15.0  # 25 - 10


def test_a_game_sat_out_in_the_middle_cant_be_locked() -> None:
    # Three games with means 20, 10, 6: V(3) = 6, V(2) = max(10, 6) = 10, V(1) = max(20, 10) = 20.
    # Game 1 sat out (0): can't be locked, move on. Game 2: 7 < V(3) = 6? No, 7 >= 6: locks 7.
    three = ((D12, 20.0, 0.0, 1.0), (D13, 10.0, 0.0, 1.0), (D14, 6.0, 0.0, 1.0))
    g = grade(
        lock_call(upcoming=three),
        world(CURRENT, bx(D12, 0.0, played=False), bx(D13, 7.0)),
    )
    assert g.lift.value == 18.0  # LOCK 25 - waiting 7


def test_a_sat_out_game_cant_be_locked_even_where_the_engine_rule_would() -> None:
    # Means 5 and 0: V(2) = 0, V(1) = max(5, 0) = 5. Game 1 sat out scores 0, and 0 >= V(2) = 0
    # would lock it under the engine's rule (waiting 0). The ADR moves on: game 2 scores 9.
    # LOCK 25 - waiting 9 = 16.
    g = grade(
        lock_call(wait=5.0, upcoming=((D12, 5.0, 0.0, 1.0), (D14, 0.0, 0.0, 1.0))),
        world(CURRENT, bx(D12, 0.0, played=False), bx(D14, 9.0)),
    )
    assert g.lift.value == 16.0


def test_a_sat_out_last_game_scores_zero() -> None:
    # Game 1: 8 < 10, move on. Game 2 sat out and is last: waiting = 0.
    # LOCK 25 - 0 = 25; waiting 0 <= 25 so y = 1.
    g = grade(lock_call(), world(CURRENT, bx(D12, 8.0), bx(D14, 0.0, played=False)))
    assert (g.lift.value, g.confidence.value) == (25.0, 1.0)


def test_equal_scores_are_equal_within_a_billionth() -> None:
    # Game 1: 25 locks (25 >= 10): waiting = current = 25. LOCK lift = 0. LOCK: 25 <= 25, y = 1.
    # PASS: waiting scored more than 25? No: y = 0. A gap of 1e-10 is still equal.
    same = world(CURRENT, bx(D12, 25.0))
    assert (grade(lock_call(), same).lift.value, grade(lock_call(), same).confidence.value) == (
        0.0, 1.0
    )  # fmt: skip
    assert grade(lock_call("pass", "lock"), same).confidence.value == 0.0
    tiny = world(CURRENT, bx(D12, 25.0 + 1e-10))
    assert grade(lock_call(), tiny).confidence.value == 1.0
    assert grade(lock_call("pass", "lock"), tiny).confidence.value == 0.0


def test_a_missing_row_before_the_lock_waits_for_the_second_result() -> None:
    # Game 1 has no row, so the replay can't continue: missing box score, in both results.
    # The second result (48 hours after the close) takes it as a sat-out game: 0, move on; game 2
    # scores 30: waiting 30, lift 25 - 30 = -5.
    ctx = world(CURRENT, bx(D14, 30.0))
    soon = grade(lock_call(), ctx, END + timedelta(hours=47, minutes=59))
    assert kind(soon.lift) == cant(Reason.MISSING_BOX)
    assert kind(soon.lift_all) == cant(Reason.MISSING_BOX)  # not yet 48 hours
    exact = grade(lock_call(), ctx, END + timedelta(hours=48))
    assert kind(exact.lift) == cant(Reason.MISSING_BOX)
    assert (exact.lift_all.status, exact.lift_all.value) == (Status.SCORED, -5.0)
    assert (exact.confidence_all.status, exact.confidence_all.value) == (Status.SCORED, 0.0)


def test_a_missing_row_after_the_lock_isnt_needed() -> None:
    # Game 1 scores 12 and locks; game 2's missing row is never reached. lift 25 - 12 = 13.
    g = grade(lock_call(), world(CURRENT, bx(D12, 12.0)))
    assert (g.lift.status, g.lift.value) == (Status.SCORED, 13.0)


def test_the_current_game_must_be_a_real_score_never_zero() -> None:
    later = (bx(D12, 12.0), bx(D14, 30.0))
    missing = world(*later)
    unplayed = world(Box(GAME, D10, False, 0.0), *later)
    for ctx in (missing, unplayed):
        g = grade(lock_call(), ctx, END + timedelta(hours=49))
        for r in (g.lift, g.confidence, g.lift_all, g.confidence_all):
            assert kind(r) == cant(Reason.NO_CURRENT_GAME)


@pytest.mark.parametrize(
    ("extra", "changed"),
    [
        (bx(D15, 5.0), True),  # the week's last day, played
        (bx(D15, 0.0, played=False), True),  # the week's last day, sat out
        (bx(D13, 5.0), True),  # a date inside the week the forecast didn't list
        (bx(D16, 5.0), False),  # the day after the week: not covered
    ],
)
def test_a_box_score_on_an_unlisted_date_means_the_schedule_changed(
    extra: Box, changed: bool
) -> None:
    # Window ends Nov 16 08:00 ET, so the week's last day is Nov 15. A row on a date after the
    # latest game through Nov 15 that the forecast didn't list changes the schedule, played or not.
    ctx = world(CURRENT, bx(D12, 12.0), extra)
    g = grade(lock_call(), ctx, END + timedelta(hours=49))
    expect = cant(Reason.SCHEDULE_CHANGED) if changed else (Status.SCORED, None)
    assert kind(g.lift) == expect
    assert kind(g.lift_all) == expect  # it applies to the second result too


def test_schedule_changed_comes_before_missing_box_score() -> None:
    g = grade(lock_call(), world(CURRENT, bx(D13, 5.0)))  # game 1 and 2 rows missing too
    assert kind(g.lift) == cant(Reason.SCHEDULE_CHANGED)


@pytest.mark.parametrize(("saved", "mismatch"), [(20.049, False), (20.051, True)])
def test_a_replay_gap_over_five_hundredths_is_a_mismatch(saved: float, mismatch: bool) -> None:
    # The forecasts give V(1) = 20 exactly, so a saved 20.049 is 0.049 away (fine) and 20.051 is
    # 0.051 away (a mismatch).
    g = grade(lock_call(wait=saved), world(CURRENT, bx(D12, 12.0)))
    expect = cant(Reason.REPLAY_MISMATCH) if mismatch else (Status.SCORED, None)
    assert kind(g.lift) == expect
    assert kind(g.confidence) == expect


def test_value_of_waiting_uses_the_play_probability() -> None:
    # Game 1 plays half the time: V(1) = 0.5*20 + 0.5*10 = 15. Saved 15 fits.
    ok = lock_call(wait=15.0, upcoming=((D12, 20.0, 0.0, 0.5), (D14, 10.0, 0.0, 1.0)))
    assert grade(ok, world(CURRENT, bx(D12, 12.0))).lift.status is Status.SCORED
    off = lock_call(wait=20.0, upcoming=((D12, 20.0, 0.0, 0.5), (D14, 10.0, 0.0, 1.0)))
    assert kind(grade(off, world(CURRENT, bx(D12, 12.0))).lift) == cant(Reason.REPLAY_MISMATCH)


def test_reasons_are_checked_in_a_fixed_order() -> None:
    # Everything is wrong at once: the mismatch wins, then rules, player, current game.
    bad = lock_call(wait=99.0)
    nothing = CallContext()
    assert kind(grade(bad, nothing).lift) == cant(Reason.REPLAY_MISMATCH)
    assert kind(grade(lock_call(), nothing).lift) == cant(Reason.MISSING_RULES)
    no_player = world(rules=True, players=())
    assert kind(grade(lock_call(), no_player).lift) == cant(Reason.MISSING_PLAYER)
    assert kind(grade(lock_call(), world()).lift) == cant(Reason.NO_CURRENT_GAME)


def test_matching_choices_score_zero_with_every_input_missing() -> None:
    g = grade(lock_call("lock", "lock"), CallContext())
    assert (g.lift.status, g.lift.value) == (Status.SCORED, 0.0)
    assert g.differ is False
    assert kind(g.confidence) == cant(Reason.MISSING_RULES)  # confidence still needs everything


def test_the_same_player_and_game_in_two_leagues_are_two_calls() -> None:
    calls = [lock_call(league=LEAGUE), lock_call(league=OTHER_LEAGUE)]
    heads, repeats = headline_calls(calls)
    assert (len(heads), repeats) == (2, [])


# ---------------------------------------------------------------- windows and unreadable


def test_waiting_until_the_window_closes() -> None:
    ctx = world(CURRENT, bx(D12, 12.0))
    before = grade(lock_call(), ctx, END - timedelta(seconds=1))
    assert kind(before.lift) == (Status.WAITING, Reason.WINDOW_OPEN)
    assert kind(before.confidence_all) == (Status.WAITING, Reason.WINDOW_OPEN)
    assert before.closed is False
    assert grade(lock_call(), ctx, END).lift.status is Status.SCORED
    assert grade(lock_call(), ctx, END + timedelta(seconds=1)).lift.status is Status.SCORED


def test_an_unreadable_call_is_one_reason_not_a_crash() -> None:
    ctx = world(CURRENT, bx(D12, 12.0))
    no_upcoming = lock_call(detail={"week": 4, "latest_game_date": "2026-11-10"})
    assert kind(grade(no_upcoming, ctx).lift) == cant(Reason.UNREADABLE)
    assert kind(grade(lock_call(inputs={}), ctx).confidence) == cant(Reason.UNREADABLE)
    assert kind(grade(lock_call(key="lock_or_pass:nope"), ctx).lift) == cant(Reason.UNREADABLE)
    no_claim = grade(lock_call(None, "pass"), ctx)
    assert kind(no_claim.lift) == cant(Reason.UNREADABLE)
    assert kind(no_claim.confidence) == cant(Reason.UNREADABLE)
    assert no_claim.differ is None
    # Only the baseline's choice is unreadable: lift needs it, confidence doesn't.
    no_base = grade(lock_call("lock", None), ctx)
    assert kind(no_base.lift) == cant(Reason.UNREADABLE)
    assert (no_base.confidence.status, no_base.confidence.value) == (Status.SCORED, 1.0)
    bad_forecast = lock_call(
        detail={"week": 4, "latest_game_date": "2026-11-10", "value_of_waiting": 20.0,
                "upcoming": [{"date": "2026-11-12"}]},
    )  # fmt: skip
    assert kind(grade(bad_forecast, ctx).lift) == cant(Reason.UNREADABLE)


def test_the_second_result_changes_only_missing_box_score() -> None:
    # A no-current-game call stays unscorable in the second result; a call that was already scored
    # keeps exactly the same results; only the missing-box case gains one.
    late = END + timedelta(hours=48)
    scored = grade(lock_call(), world(CURRENT, bx(D12, 12.0)), late)
    assert (scored.lift_all, scored.confidence_all) == (scored.lift, scored.confidence)
    stuck = grade(lock_call(), world(bx(D12, 12.0)), late)
    assert (stuck.lift_all, stuck.confidence_all) == (stuck.lift, stuck.confidence)
    gained = grade(lock_call(), world(CURRENT, bx(D14, 30.0)), late)
    assert gained.lift.status is Status.CANT_GRADE
    assert gained.lift_all.status is Status.SCORED


def test_a_second_result_before_the_48_hours_is_the_main_result() -> None:
    ctx = world(CURRENT, bx(D14, 30.0))
    g = grade(lock_call(), ctx, END + timedelta(hours=48) - timedelta(seconds=1))
    assert (g.lift_all, g.confidence_all) == (g.lift, g.confidence)


# ------------------------------------------------------------------------ headline calls


def stream_call(
    add: UUID, drop: UUID, *, week: int = 4, league: UUID = LEAGUE, created: datetime = CREATED,
    lineups: object = None, key: str | None = None, inputs: object = None,
) -> SavedCall:  # fmt: skip
    detail: dict[str, object] = {"week": week}
    if lineups is not None:
        detail["lineups"] = lineups
    return SavedCall(
        id=UUID(int=abs(hash((add, drop, week, league, created))) % 10**12),
        league_id=league, call_type="stream", key=key or f"stream:{week}:{add}:{drop}",
        created_at=created, window_end=END, confidence=0.6,
        claim={"text": "x", "moves": []}, baseline_call={"text": "x", "moves": []},
        inputs={"settings_version": 1} if inputs is None else inputs, detail=detail,
    )  # fmt: skip


def test_streaming_headline_is_the_first_call_for_each_league_week_and_add() -> None:
    a, d1, d2, other_add = (UUID(int=n) for n in (11, 12, 13, 14))
    first = stream_call(a, d1, created=CREATED)
    again = stream_call(a, d2, created=CREATED + timedelta(days=1))  # same add, other drop
    other = stream_call(other_add, d1, created=CREATED + timedelta(days=1))
    next_week = stream_call(a, d1, week=5, created=CREATED + timedelta(days=2))
    other_league = stream_call(a, d1, league=OTHER_LEAGUE, created=CREATED + timedelta(days=3))
    heads, repeats = headline_calls([again, other, first, next_week, other_league])
    assert {c.key for c in heads} == {
        first.key, other.key, next_week.key, other_league.key
    }  # fmt: skip
    assert [c.key for c in repeats] == [again.key]


def test_the_first_call_by_created_at_then_by_key() -> None:
    a, d1, d2 = UUID(int=21), UUID(int=22), UUID(int=23)
    low, high = sorted((d1, d2), key=str)
    same_moment = [stream_call(a, high), stream_call(a, low)]
    heads, repeats = headline_calls(same_moment)
    assert [c.key for c in heads] == [
        f"stream:4:{a}:{low}"
    ]  # a tie goes to the key that sorts first
    assert [c.key for c in repeats] == [f"stream:4:{a}:{high}"]


def test_a_repeat_never_replaces_a_headline_call_that_cant_be_graded() -> None:
    a, d1, d2 = UUID(int=31), UUID(int=32), UUID(int=33)
    broken = stream_call(a, d1, created=CREATED)  # saved without lineups
    good = stream_call(
        a,
        d2,
        created=CREATED + timedelta(days=1),
        lineups={"no_move": {}, "engine": {}, "baseline": {}},
    )
    heads, _ = headline_calls([broken, good])
    assert [c.key for c in heads] == [broken.key]
    g = grade(heads[0], CallContext())
    assert kind(g.lift) == cant(Reason.NO_LINEUPS)


def odds_call(
    week: int = 4, *, p: float = 0.7, league: UUID = LEAGUE, day: str = "2026-11-09",
    created: datetime = CREATED, detail: dict[str, object] | None = None,
) -> SavedCall:  # fmt: skip
    return SavedCall(
        id=UUID(int=abs(hash((week, p, league, day, created))) % 10**12),
        league_id=league, call_type="matchup_odds", key=f"matchup_odds:{week}:{day}",
        created_at=created, window_end=END, confidence=p,
        claim={"text": "x", "moves": []}, baseline_call={"text": "x", "moves": []},
        inputs={"settings_version": 1}, detail={"week": week} if detail is None else detail,
    )  # fmt: skip


def test_odds_headline_is_the_first_call_for_each_league_and_week() -> None:
    a = odds_call(day="2026-11-09", created=CREATED)
    b = odds_call(day="2026-11-10", created=CREATED + timedelta(days=1))
    c = odds_call(week=5, day="2026-11-16", created=CREATED + timedelta(days=2))
    heads, repeats = headline_calls([b, c, a])
    assert {h.key for h in heads} == {a.key, c.key}
    assert [r.key for r in repeats] == [b.key]


# ---------------------------------------------------------------------------- streaming

A, B, F, G = (UUID(int=n) for n in (1, 2, 3, 4))
S1, S2 = date(2026, 11, 10), date(2026, 11, 11)


def lines(**people: list[date]) -> dict[str, list[str]]:
    return {str(UUID(int={"A": 1, "B": 2, "F": 3, "G": 4, "O": 5}[n])): [d.isoformat() for d in ds]
            for n, ds in people.items()}  # fmt: skip


# A starts both days in every lineup (shared, so it cancels and needs no rows).
# no move: A, B (B starts both days). engine: A, F (F both days). baseline: A, G (G on day 1 only).
LINEUPS = {
    "no_move": lines(A=[S1, S2], B=[S1, S2]),
    "engine": lines(A=[S1, S2], F=[S1, S2]),
    "baseline": lines(A=[S1, S2], G=[S1]),
}


def sworld(
    *boxes: tuple[UUID, Box], rules: bool = True, players: tuple[UUID, ...] = (A, B, F, G)
) -> CallContext:
    by: dict[UUID, list[Box]] = {}
    for pid, box in boxes:
        by.setdefault(pid, []).append(box)
    return CallContext(rules_found=rules, existing_players=frozenset(players), boxes=by)


def pts(pid: UUID, day: date, points: float, played: bool = True) -> tuple[UUID, Box]:
    return pid, Box(UUID(int=day.toordinal() * 10 + pid.int), day, played, points)


FULL = (
    pts(F, S1, 30.0), pts(F, S2, 20.0), pts(B, S1, 5.0), pts(B, S2, 10.0), pts(G, S1, 12.0),
)  # fmt: skip


def sgrade(world_: CallContext, lineups: object = LINEUPS, **kw: object) -> CallGrade:
    now = kw.pop("now", AFTER)
    call = stream_call(F, B, lineups=lineups, **kw)  # type: ignore[arg-type]
    return grade(call, world_, now)  # type: ignore[arg-type]


def test_streaming_lift_and_confidence_use_only_the_differing_player_days() -> None:
    # Lift, engine vs baseline: the engine alone starts F on day 1 (30) and day 2 (20) = 50.
    # The baseline alone starts G on day 1 = 12. Shared A cancels (no rows for it at all).
    # lift = 50 - 12 = 38.
    # Confidence, engine vs no move: engine alone F = 50; no move alone B = 5 + 10 = 15.
    # 50 > 15, so y = 1 (the margin is 35).
    g = sgrade(sworld(*FULL))
    assert (g.lift.value, g.lift.engine, g.lift.other) == (38.0, 50.0, 12.0)
    assert (g.confidence.value, g.confidence.engine, g.confidence.other) == (1.0, 50.0, 15.0)
    assert g.differ is True


def test_streaming_confidence_event_is_strict_and_can_lose() -> None:
    # B scores 40 on both days: no move alone = 80 against the engine's 50: y = 0.
    losing = sworld(pts(F, S1, 30.0), pts(F, S2, 20.0), pts(B, S1, 40.0), pts(B, S2, 40.0),
                    pts(G, S1, 12.0))  # fmt: skip
    assert sgrade(losing).confidence.value == 0.0
    # Equal totals: B = 25 + 25 = 50 = the engine's 50. Equal means it didn't happen: y = 0.
    tied = sworld(pts(F, S1, 30.0), pts(F, S2, 20.0), pts(B, S1, 25.0), pts(B, S2, 25.0),
                  pts(G, S1, 12.0))  # fmt: skip
    assert sgrade(tied).confidence.value == 0.0


def test_streaming_lift_signs() -> None:
    # Baseline's G scores 70 on day 1: lift = 50 - 70 = -20.
    g = sgrade(sworld(*FULL[:4], pts(G, S1, 70.0)))
    assert g.lift.value == -20.0
    # A baseline that scores exactly what the engine's 50 does: lift 0 (a differing, equal pair).
    even = sgrade(sworld(*FULL[:4], pts(G, S1, 50.0)))
    assert even.lift.value == 0.0
    assert even.differ is True


def test_one_comparison_can_need_a_row_the_other_doesnt() -> None:
    no_g = sworld(*FULL[:4])  # G has no row: only the lift (vs baseline) needs it
    g = sgrade(no_g)
    assert kind(g.lift) == cant(Reason.MISSING_BOX)
    assert (g.confidence.status, g.confidence.value) == (Status.SCORED, 1.0)
    no_b = sworld(pts(F, S1, 30.0), pts(F, S2, 20.0), pts(G, S1, 12.0))  # only confidence needs B
    g2 = sgrade(no_b)
    assert (g2.lift.status, g2.lift.value) == (Status.SCORED, 38.0)
    assert kind(g2.confidence) == cant(Reason.MISSING_BOX)


def test_a_missing_streaming_row_is_zero_in_the_second_result_only() -> None:
    late = END + timedelta(hours=48)
    # G missing -> counted 0: lift = 50 - 0 = 50. B missing -> no move alone = 0: 50 - 0 > 0, y = 1.
    g = sgrade(sworld(*FULL[:4]), now=late)
    assert kind(g.lift) == cant(Reason.MISSING_BOX)
    assert g.lift_all.value == 50.0
    g2 = sgrade(sworld(pts(F, S1, 30.0), pts(F, S2, 20.0), pts(G, S1, 12.0)), now=late)
    assert g2.confidence_all.value == 1.0
    assert g2.lift_all.value == 38.0


def test_identical_lineups_need_nothing_else() -> None:
    same = {"no_move": lines(A=[S1]), "engine": lines(A=[S1]), "baseline": lines(A=[S1])}
    g = sgrade(CallContext(), lineups=same, inputs={})  # no rules, players or rows at all
    assert (g.lift.status, g.lift.value) == (Status.SCORED, 0.0)
    assert (g.confidence.status, g.confidence.value) == (Status.SCORED, 0.0)
    assert g.differ is False


def test_a_null_baseline_keeps_the_confidence_result() -> None:
    nobase = {**LINEUPS, "baseline": None}
    g = sgrade(sworld(*FULL), lineups=nobase)
    assert kind(g.lift) == cant(Reason.NO_BASELINE)
    assert (g.confidence.status, g.confidence.value) == (Status.SCORED, 1.0)
    assert g.differ is None  # the two choices aren't both known


def test_no_lineups_key_is_always_the_reason() -> None:
    g = sgrade(CallContext(), lineups=None)  # saved without the key
    assert kind(g.lift) == cant(Reason.NO_LINEUPS)
    assert kind(g.confidence) == cant(Reason.NO_LINEUPS)
    assert g.differ is None


@pytest.mark.parametrize(
    "bad",
    ["oops", {"no_move": {}, "engine": {}}, {"no_move": {}, "engine": {"x": ["2026-11-10"]},
                                             "baseline": None}],
)  # fmt: skip
def test_unreadable_lineups_are_an_unreadable_call(bad: object) -> None:
    g = sgrade(sworld(*FULL), lineups=bad)
    assert kind(g.lift) == cant(Reason.UNREADABLE)


def test_an_unreadable_baseline_leaves_confidence_alone() -> None:
    g = sgrade(sworld(*FULL), lineups={**LINEUPS, "baseline": {"x": 1}})
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert g.confidence.status is Status.SCORED


def test_a_postponed_game_is_a_missing_box_score() -> None:
    # F's day-2 game moved to Nov 13 (a row there with 99 points). Day 2 has no row: missing, and
    # the 99 on the new date never counts. In the second result it is 0: engine = 30 + 0.
    moved = sworld(pts(F, S1, 30.0), pts(F, date(2026, 11, 13), 99.0), pts(B, S1, 5.0),
                   pts(B, S2, 10.0), pts(G, S1, 12.0))  # fmt: skip
    g = sgrade(moved, now=END + timedelta(hours=48))
    assert kind(g.lift) == cant(Reason.MISSING_BOX)
    assert g.lift_all.value == 18.0  # (30 + 0) - 12


def test_a_game_sat_out_scores_zero_in_streaming() -> None:
    # F's day 2 is played=False: 0. Engine alone = 30 + 0 = 30; baseline G = 12: lift 18.
    g = sgrade(sworld(pts(F, S1, 30.0), pts(F, S2, 0.0, played=False), pts(B, S1, 5.0),
                      pts(B, S2, 10.0), pts(G, S1, 12.0)))  # fmt: skip
    assert g.lift.value == 18.0


def test_streaming_reasons_run_in_order() -> None:
    assert kind(sgrade(CallContext()).lift) == cant(Reason.MISSING_RULES)
    assert kind(sgrade(sworld(*FULL, players=(A,))).lift) == cant(Reason.MISSING_PLAYER)
    assert kind(sgrade(sworld()).lift) == cant(Reason.MISSING_BOX)
    assert kind(sgrade(sworld(*FULL), inputs={}).lift) == cant(Reason.UNREADABLE)


def test_a_merged_player_matters_only_where_the_days_differ() -> None:
    # O (a merged-away player, not in `players`) in a differing player-day: missing player.
    old = UUID(int=5)
    differing = {**LINEUPS, "engine": {**LINEUPS["engine"], str(old): [S1.isoformat()]}}
    assert kind(sgrade(sworld(*FULL), lineups=differing).lift) == cant(Reason.MISSING_PLAYER)
    # O in a shared player-day (all three lineups start him on day 1): cancels out, scored.
    shared = {k: {**v, str(old): [S1.isoformat()]} for k, v in LINEUPS.items() if v}
    assert sgrade(sworld(*FULL), lineups=shared).lift.value == 38.0
    # O in no lineup: irrelevant.
    assert sgrade(sworld(*FULL, players=(A, B, F, G))).lift.value == 38.0


def test_a_merge_splits_streaming_headline_calls() -> None:
    old, new, drop = UUID(int=41), UUID(int=42), UUID(int=43)
    calls = [stream_call(old, drop), stream_call(new, drop, created=CREATED + timedelta(days=1))]
    assert len(headline_calls(calls)[0]) == 2  # a match is never guessed


# --------------------------------------------------------------------------------- odds

OPENING = date(2026, 10, 21)  # week 4 (Nov 9 to Nov 15) is scoring periods 20 to 26
MINE = tuple(str(n) for n in range(20, 24))
THEIRS = tuple(str(n) for n in range(20, 24))


def owld(
    winner: str | None = "home", side: str = "home", mine: tuple[str, ...] = MINE,
    theirs: tuple[str, ...] = THEIRS, *, espn: bool = True, opponent: bool = True,
    opening: date | None = OPENING, found: bool = True,
) -> CallContext:  # fmt: skip
    return CallContext(
        is_espn=espn,
        calendar=None if opening is None else MatchupCalendar(opening),
        matchup=Matchup(opponent, winner, side, mine, theirs) if found else None,
    )


@pytest.mark.parametrize(
    ("winner", "side", "lift", "y"),
    [
        # p = 0.7. A win: y = 1, lift = 0.25 - (0.7 - 1)^2 = 0.25 - 0.09 = 0.16.
        ("home", "home", 0.16, 1.0),
        ("away", "away", 0.16, 1.0),
        # A loss: y = 0, lift = 0.25 - (0.7 - 0)^2 = 0.25 - 0.49 = -0.24.
        ("away", "home", -0.24, 0.0),
        ("home", "away", -0.24, 0.0),
    ],
)
def test_odds_lift_is_a_brier_improvement(winner: str, side: str, lift: float, y: float) -> None:
    g = grade(odds_call(p=0.7), owld(winner, side))
    assert g.lift.status is Status.SCORED
    assert g.lift.value == pytest.approx(lift, abs=1e-12)
    assert g.confidence.value == y
    assert g.differ is None


def test_odds_a_tie_is_counted_not_scored() -> None:
    g = grade(odds_call(), owld("tie"))
    assert kind(g.lift) == cant(Reason.TIE)
    assert kind(g.confidence) == cant(Reason.TIE)


def test_odds_checks_run_in_order() -> None:
    call = odds_call()
    # 1. not ESPN wins over everything else (even no matchup).
    assert kind(grade(call, owld(espn=False, found=False)).lift) == cant(Reason.NOT_ESPN)
    # 2. no matchup, or only one team.
    assert kind(grade(call, owld(found=False)).lift) == cant(Reason.NO_MATCHUP)
    assert kind(grade(call, owld(opponent=False)).lift) == cant(Reason.NO_MATCHUP)
    # 3. no official winner yet: waiting, even though the periods would also fail.
    undecided = grade(call, owld(None, mine=()))
    assert kind(undecided.lift) == (Status.WAITING, Reason.NO_WINNER)
    assert kind(undecided.confidence) == (Status.WAITING, Reason.NO_WINNER)
    # 4. wrong periods come before the tie check.
    assert kind(grade(call, owld("tie", mine=())).lift) == cant(Reason.WRONG_PERIODS)


@pytest.mark.parametrize(
    "bad",
    [
        {"mine": ()},  # an empty list on one side
        {"theirs": ()},  # and on the other
        {"mine": ("19", "20")},  # a period before the week (week 4 starts at period 20)
        {"theirs": ("26", "27")},  # one after it
        {"mine": ("27",)},
        {"theirs": ("19",)},
        {"mine": ("x",)},
        {"opening": None},  # no opening night to count from
    ],
)
def test_odds_wrong_scoring_periods(bad: dict[str, object]) -> None:
    g = grade(odds_call(), owld("home", **bad))  # type: ignore[arg-type]
    assert kind(g.lift) == cant(Reason.WRONG_PERIODS)


def test_odds_periods_on_the_edges_of_the_week_are_fine() -> None:
    assert grade(odds_call(), owld("home", mine=("20", "26"), theirs=("26",))).lift.status is (
        Status.SCORED
    )


def test_odds_waits_for_the_window_and_an_unreadable_week_is_unreadable() -> None:
    assert kind(grade(odds_call(), owld(), END - timedelta(seconds=1)).lift) == (
        Status.WAITING, Reason.WINDOW_OPEN
    )  # fmt: skip
    assert kind(grade(odds_call(detail={}), owld()).lift) == cant(Reason.UNREADABLE)


def test_the_second_result_is_never_different_for_odds() -> None:
    g = grade(odds_call(), owld(), END + timedelta(hours=60))
    assert (g.lift_all, g.confidence_all) == (g.lift, g.confidence)


# =================================================================================== NEW
# Added for the ADR's rules on several rows a date, the current game, repeated dates in
# `upcoming`, keys and weeks, and the order of checks. Every expected number is worked out here.

D11 = date(2026, 11, 11)
LOW, HIGH = UUID(int=301), UUID(int=302)  # two games of one player on one date
GONE = object()  # a detail field removed from a call


def rows_on(
    day: date, specs: tuple[tuple[bool, float], tuple[bool, float]], swap: bool, reverse: bool
) -> list[Box]:
    """Two rows (played?, points) on one date. `swap` swaps which one has the lower game ID,
    `reverse` reverses the order they arrive in: the answer must not depend on either."""
    ids = (HIGH, LOW) if swap else (LOW, HIGH)
    rows = [
        Box(ids[i], day, played, points if played else 0.0)
        for i, (played, points) in enumerate(specs)
    ]
    return rows[::-1] if reverse else rows


ORDERINGS = pytest.mark.parametrize(("swap", "reverse"), [(0, 0), (0, 1), (1, 0), (1, 1)])


def edit(call: SavedCall, **fields: object) -> SavedCall:
    """The same call with some `detail` fields changed (GONE removes one)."""
    detail = {k: v for k, v in call.detail.items()}
    for name, value in fields.items():
        if value is GONE:
            detail.pop(name, None)
        else:
            detail[name] = value
    return replace(call, detail=detail)


# ---- several rows on one date, lock or pass (upcoming: D12 mean 20, D14 mean 10, so V(2) = 10)


@ORDERINGS
def test_a_sat_out_row_beside_a_played_row_on_a_later_game_date(swap: int, reverse: bool) -> None:
    # D12 rows: sat out (0) and played 12. He played, so his points are 12 (the sat-out row never
    # hides it). 12 >= V(2) = 10, so the replay locks D12: waiting = 12. LOCK 25 - PASS 12 = 13;
    # waiting 12 <= 25, so the LOCK call was right: y = 1.
    two = rows_on(D12, ((False, 0.0), (True, 12.0)), bool(swap), bool(reverse))
    g = grade(lock_call(), world(CURRENT, *two))
    assert (g.lift.status, g.lift.value, g.lift.other) == (Status.SCORED, 13.0, 12.0)
    assert (g.confidence.status, g.confidence.value) == (Status.SCORED, 1.0)


@ORDERINGS
def test_two_sat_out_rows_on_a_later_game_date_are_one_sat_out_game(
    swap: int, reverse: bool
) -> None:
    # D12: both rows sat out, so he sat out: that game can't be locked, move on. D14 is the last
    # game and he scored 30: waiting = 30. LOCK 25 - PASS 30 = -5. 30 > 25: LOCK wrong, y = 0.
    two = rows_on(D12, ((False, 0.0), (False, 0.0)), bool(swap), bool(reverse))
    g = grade(lock_call(), world(CURRENT, *two, bx(D14, 30.0)))
    assert (g.lift.value, g.confidence.value) == (-5.0, 0.0)


@ORDERINGS
def test_two_played_rows_on_a_later_game_date_are_added(swap: int, reverse: bool) -> None:
    # D12: 7 and 6 played, total 13 >= V(2) = 10: locks, waiting = 13 (judged one at a time, 7 < 10
    # would go on to D14, which has no row). LOCK 25 - PASS 13 = 12; 13 <= 25: y = 1.
    two = rows_on(D12, ((True, 7.0), (True, 6.0)), bool(swap), bool(reverse))
    g = grade(lock_call(), world(CURRENT, *two))
    assert (g.lift.value, g.lift.other, g.confidence.value) == (12.0, 13.0, 1.0)


@ORDERINGS
def test_missing_as_zero_with_several_rows_on_a_date(swap: int, reverse: bool) -> None:
    # D12: both rows sat out. D14 has no row. Main result: the replay needs D14, which is missing.
    # 48 hours after the window ends, D14 counts as a sat-out game; it is the last game, so
    # waiting = 0. LOCK 25 - PASS 0 = 25; 0 <= 25: y = 1.
    two = rows_on(D12, ((False, 0.0), (False, 0.0)), bool(swap), bool(reverse))
    g = grade(lock_call(), world(CURRENT, *two), END + timedelta(hours=48))
    assert kind(g.lift) == cant(Reason.MISSING_BOX)
    assert (g.lift_all.value, g.confidence_all.value) == (25.0, 1.0)


# ---- the current game is found by its game ID


def test_other_rows_on_the_current_games_date_never_stand_in_for_it() -> None:
    # Two other games the same date with lower IDs, listed first: a sat-out row and a 99-point
    # game. The current game (ID 200) scored 25. Lift = 25 - 12 = 13 as without them.
    other_sat = Box(UUID(int=50), D10, False, 0.0)
    other_big = Box(UUID(int=60), D10, True, 99.0)
    g = grade(lock_call(), world(other_sat, other_big, CURRENT, bx(D12, 12.0)))
    assert (g.lift.value, g.lift.engine) == (13.0, 25.0)


def test_a_sat_out_current_game_is_no_current_score_whatever_else_he_played() -> None:
    # The current game's own row says he sat out. A 99-point row for another game that date
    # doesn't count for it.
    sat_current = Box(GAME, D10, False, 0.0)
    g = grade(lock_call(), world(sat_current, Box(UUID(int=60), D10, True, 99.0), bx(D12, 12.0)))
    assert kind(g.lift) == cant(Reason.NO_CURRENT_GAME)
    assert kind(g.confidence) == cant(Reason.NO_CURRENT_GAME)


@pytest.mark.parametrize(
    "moved_to",
    [
        D13,  # after the latest game date, a date that isn't in `upcoming` (D12 and D14)
        D12,  # after it, on a date that is in `upcoming`
        date(2026, 11, 9),  # before it
    ],
)
def test_a_current_game_on_another_date_is_a_schedule_change(moved_to: date) -> None:
    # latest_game_date is D10. Its row is on another date: schedule changed, for both results,
    # and for the second result too. (D12's own row is there, so nothing else is missing.)
    moved = Box(GAME, moved_to, True, 25.0)
    ctx = world(moved, bx(D12, 12.0, game=UUID(int=999)))
    g = grade(lock_call(), ctx, END + timedelta(hours=48))
    for result in (g.lift, g.confidence, g.lift_all, g.confidence_all):
        assert kind(result) == cant(Reason.SCHEDULE_CHANGED)


def test_a_second_row_on_an_unlisted_date_changes_the_schedule_even_beside_a_listed_one() -> None:
    # Every row is checked, not one a date: D13 isn't in `upcoming`, and a row on D13 with the
    # lower game ID listed before another D13 row still counts as a change. Here D12 is fine
    # (12 points) and D13 has a sat-out row.
    ctx = world(CURRENT, bx(D12, 12.0), Box(UUID(int=7), D13, False, 0.0))
    g = grade(lock_call(), ctx)
    assert kind(g.lift) == cant(Reason.SCHEDULE_CHANGED)


def test_a_second_row_of_the_current_game_on_an_unlisted_date_is_a_schedule_change() -> None:
    # No row is skipped, not even one that carries the current game's ID: the current game is
    # on its own date (D10) and a second row for the same game ID sits on D13, which isn't in
    # `upcoming`. The rule is every row, so this is "schedule changed". (The table has one row
    # a player and game, so only a unit test can reach this.)
    ctx = world(CURRENT, bx(D12, 12.0), Box(GAME, D13, False, 0.0))
    g = grade(lock_call(), ctx)
    assert kind(g.lift) == cant(Reason.SCHEDULE_CHANGED)
    assert kind(g.confidence) == cant(Reason.SCHEDULE_CHANGED)


# ---- two entries in `upcoming` on one date

DUP = ((D11, 20.0, 0.0, 1.0), (D12, 10.0, 0.0, 1.0), (D12, 10.0, 0.0, 1.0))
# Means 20, 10, 10, no spread: V(3) = 10, V(2) = max(10, 10) = 10, V(1) = max(20, 10) = 20.
DUP_WORLD = world(CURRENT, bx(D11, 25.0), bx(D12, 5.0))  # the replay would lock D11: 25 >= 10


def test_two_upcoming_games_on_one_date_are_unreadable_when_the_choices_differ() -> None:
    g = grade(lock_call(upcoming=DUP), DUP_WORLD)
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)


def test_two_upcoming_games_on_one_date_leave_a_matching_lift_at_zero() -> None:
    g = grade(lock_call("lock", "lock", upcoming=DUP), DUP_WORLD)
    assert (g.lift.status, g.lift.value) == (Status.SCORED, 0.0)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)


def test_two_upcoming_games_on_one_date_come_before_the_replay_mismatch() -> None:
    # The saved value of waiting (99) is far from the replay's 20: a mismatch. The repeated date is
    # found first, while reading the saved call.
    g = grade(lock_call(upcoming=DUP, wait=99.0), DUP_WORLD)
    assert kind(g.lift) == cant(Reason.UNREADABLE)


# ---- every result needs the call's key and saved week


LOCK_CTX = world(CURRENT, bx(D12, 12.0))  # everything else about the call is gradable


@pytest.mark.parametrize(("claim", "base"), [("lock", "pass"), ("lock", "lock")])
def test_lock_with_an_unreadable_key_has_no_results_and_unknown_choices(
    claim: str, base: str
) -> None:
    g = grade(lock_call(claim, base, key="lock_or_pass:nope"), LOCK_CTX)
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)
    assert g.differ is None


@pytest.mark.parametrize("week", [GONE, "4", 4.5, None])
@pytest.mark.parametrize(
    ("claim", "base", "differ"), [("lock", "pass", True), ("lock", "lock", False)]
)
def test_lock_with_a_missing_or_unreadable_week_has_no_results(
    week: object, claim: str, base: str, differ: bool
) -> None:
    # Choices match or differ, both results are unreadable; the choices are still known.
    g = grade(edit(lock_call(claim, base), week=week), LOCK_CTX)
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)
    assert g.differ is differ
    assert g.week is None


def test_a_call_with_an_unreadable_key_or_week_still_waits_until_its_window_closes() -> None:
    early = END - timedelta(seconds=1)
    for call in (lock_call(key="lock_or_pass:nope"), edit(lock_call(), week=GONE)):
        g = grade(call, LOCK_CTX, early)
        assert kind(g.lift) == (Status.WAITING, Reason.WINDOW_OPEN)


def test_stream_key_and_week_rules() -> None:
    same = {"no_move": lines(B=[S1]), "engine": lines(F=[S1]), "baseline": lines(F=[S1])}
    # An unreadable key: both results unreadable, even with identical lineups; choices unknown.
    for lineups in (LINEUPS, same):
        bad = replace(stream_call(F, B, lineups=lineups), key=f"stream:four:{F}:{B}")
        g = grade(bad, sworld(*FULL))
        assert kind(g.lift) == cant(Reason.UNREADABLE)
        assert kind(g.confidence) == cant(Reason.UNREADABLE)
        assert g.differ is None
    # A missing or unreadable week: unreadable too, but the choices are known (differ / same).
    for week in (GONE, "4"):
        for lineups, differ in ((LINEUPS, True), (same, False)):
            g = grade(edit(stream_call(F, B, lineups=lineups), week=week), sworld(*FULL))
            assert kind(g.lift) == cant(Reason.UNREADABLE)
            assert kind(g.confidence) == cant(Reason.UNREADABLE)
            assert g.differ is differ


def test_a_stream_without_lineups_is_always_no_saved_lineups() -> None:
    # The exception: with no `lineups` key the reason is "no saved lineups", even when the key or
    # the week can't be read either.
    plain = stream_call(F, B)
    for call in (plain, replace(plain, key="stream:x"), edit(plain, week=GONE)):
        g = grade(call, sworld(*FULL))
        assert kind(g.lift) == cant(Reason.NO_LINEUPS)
        assert kind(g.confidence) == cant(Reason.NO_LINEUPS)


@pytest.mark.parametrize("fault", ["key", "week-missing", "week-text"])
def test_odds_with_an_unreadable_key_or_week_are_unreadable(fault: str) -> None:
    call = odds_call()
    if fault == "key":
        call = replace(call, key="matchup_odds:four:2026-11-09")
    else:
        call = edit(call, week=GONE if fault == "week-missing" else "4")
    g = grade(call, owld("home"))  # an otherwise gradable, decided matchup
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)


def test_an_unreadable_key_comes_before_not_espn() -> None:
    g = grade(replace(odds_call(), key="matchup_odds:x:y"), owld(espn=False))
    assert kind(g.lift) == cant(Reason.UNREADABLE)


def test_a_grade_with_a_scored_result_must_have_a_week() -> None:
    ok = grade(lock_call(), LOCK_CTX)
    assert ok.lift.status is Status.SCORED
    assert ok.league_week == (str(LEAGUE), 4)
    with pytest.raises(ValueError, match="saved week"):
        replace(ok, week=None)
    none = grade(edit(lock_call(), week=GONE), LOCK_CTX)
    with pytest.raises(ValueError, match="league-week"):
        none.league_week  # noqa: B018


def test_an_unreadable_key_leaves_how_often_choices_differ_but_an_unreadable_week_doesnt() -> None:
    # Three closed lock calls whose choices differ and whose results can't be graded:
    # bad key (choices not known), missing week (choices known), and a good one (scored).
    # How often they differ is out of the known ones: the bad-key call is left out, so 2 known,
    # both differ. Differing calls without a scored lift: the bad-key one doesn't count as
    # differing (not known); the missing-week one does: 1.
    bad_key = grade(lock_call(key="lock_or_pass:nope"), LOCK_CTX)
    no_week = grade(
        edit(lock_call(key=f"lock_or_pass:{PLAYER}:{UUID(int=201)}"), week=GONE), LOCK_CTX
    )
    own = world(Box(UUID(int=202), D10, True, 25.0), bx(D12, 12.0))  # its own current game
    good = grade(lock_call(key=f"lock_or_pass:{PLAYER}:{UUID(int=202)}"), own)
    assert (bad_key.differ, no_week.differ, good.differ) == (None, True, True)
    s = summarize(CallType.LOCK_OR_PASS, [bad_key, no_week, good], 0)
    assert (s.differ_known, s.differ_count) == (2, 2)
    assert s.main.differ_ungraded == 1
    assert s.main.lift.cant == {"unreadable call": 2}
    assert s.main.lift.scored == 1


# ---- a missing saved settings version


def test_a_missing_settings_version_is_unreadable_when_the_result_needs_points() -> None:
    # Choices differ: lift needs points, so unreadable. Choices match: lift is 0 with no points,
    # but confidence always needs them.
    differing = grade(lock_call(inputs={}), LOCK_CTX)
    assert kind(differing.lift) == cant(Reason.UNREADABLE)
    assert kind(differing.confidence) == cant(Reason.UNREADABLE)
    same = grade(lock_call("lock", "lock", inputs={}), LOCK_CTX)
    assert (same.lift.status, same.lift.value) == (Status.SCORED, 0.0)
    assert kind(same.confidence) == cant(Reason.UNREADABLE)
    streaming = grade(stream_call(F, B, lineups=LINEUPS, inputs={}), sworld(*FULL))
    assert kind(streaming.lift) == cant(Reason.UNREADABLE)
    assert kind(streaming.confidence) == cant(Reason.UNREADABLE)


# ---- several rows on one date, streaming

STREAM_LOW, STREAM_HIGH = UUID(int=401), UUID(int=402)


def stream_rows(
    pid: UUID,
    day: date,
    specs: tuple[tuple[bool, float], tuple[bool, float]],
    swap: bool,
    reverse: bool,
) -> list[tuple[UUID, Box]]:
    ids = (STREAM_HIGH, STREAM_LOW) if swap else (STREAM_LOW, STREAM_HIGH)
    rows = [(pid, Box(ids[i], day, pl, pts_ if pl else 0.0)) for i, (pl, pts_) in enumerate(specs)]
    return rows[::-1] if reverse else rows


REST = (pts(F, S2, 20.0), pts(B, S1, 5.0), pts(B, S2, 10.0), pts(G, S1, 12.0))


@ORDERINGS
def test_streaming_one_played_and_one_sat_out_row_on_a_date(swap: int, reverse: bool) -> None:
    # F day 1: played 30 and sat out: 30. Engine alone F = 30 + 20 = 50; baseline alone G = 12;
    # no move alone B = 5 + 10 = 15. Lift 50 - 12 = 38; confidence 50 > 15: y = 1.
    f1 = stream_rows(F, S1, ((True, 30.0), (False, 0.0)), bool(swap), bool(reverse))
    g = sgrade(sworld(*f1, *REST))
    assert (g.lift.value, g.lift.engine, g.confidence.value) == (38.0, 50.0, 1.0)


@ORDERINGS
def test_streaming_two_played_rows_on_a_date(swap: int, reverse: bool) -> None:
    # F day 1: 18 + 12 = 30. Same as above: engine 50, lift 38.
    f1 = stream_rows(F, S1, ((True, 18.0), (True, 12.0)), bool(swap), bool(reverse))
    g = sgrade(sworld(*f1, *REST))
    assert (g.lift.value, g.lift.engine) == (38.0, 50.0)


@ORDERINGS
def test_streaming_two_sat_out_rows_on_a_date(swap: int, reverse: bool) -> None:
    # F day 1: sat out in both rows: 0. Engine alone = 0 + 20 = 20. Lift = 20 - 12 = 8.
    # Confidence: 20 > no move's 15, y = 1.
    f1 = stream_rows(F, S1, ((False, 0.0), (False, 0.0)), bool(swap), bool(reverse))
    g = sgrade(sworld(*f1, *REST))
    assert (g.lift.value, g.lift.engine, g.confidence.value) == (8.0, 20.0, 1.0)


def test_streaming_missing_as_zero_with_several_rows_elsewhere() -> None:
    # F has no row on day 1 at all. B day 1 has two rows (sat out, 5): 5. Main result: missing.
    # 48 hours on, F day 1 counts 0: engine = 0 + 20 = 20, lift = 20 - 12 = 8.
    b1 = stream_rows(B, S1, ((False, 0.0), (True, 5.0)), False, False)
    ctx = sworld(pts(F, S2, 20.0), pts(B, S2, 10.0), pts(G, S1, 12.0), *b1)
    g = sgrade(ctx, now=END + timedelta(hours=48))
    assert kind(g.lift) == cant(Reason.MISSING_BOX)
    assert (g.lift_all.value, g.lift_all.engine) == (8.0, 20.0)
    assert (g.confidence_all.value, g.confidence_all.engine, g.confidence_all.other) == (
        1.0, 20.0, 15.0
    )  # fmt: skip


# ---- each neighbouring pair of checks, with both failing: the earlier reason wins


def test_lock_unreadable_wins_over_the_replay_mismatch() -> None:
    # No settings version (unreadable, step 0) and a saved value 99 away from the replay (step 1).
    g = grade(lock_call(inputs={}, wait=99.0), CallContext())
    assert kind(g.lift) == cant(Reason.UNREADABLE)


def test_lock_missing_rules_win_over_a_missing_player() -> None:
    g = grade(lock_call(), world(CURRENT, bx(D12, 12.0), rules=False, players=()))
    assert kind(g.lift) == cant(Reason.MISSING_RULES)


def test_lock_no_current_game_wins_over_a_schedule_change() -> None:
    # No row for the current game, and a row on D13 (not in `upcoming`).
    g = grade(lock_call(), world(bx(D13, 5.0), bx(D12, 12.0)))
    assert kind(g.lift) == cant(Reason.NO_CURRENT_GAME)


def test_lock_schedule_change_wins_over_a_missing_box_score() -> None:
    # A row on D13, and no row for D12 or D14 (the replay would need D12).
    g = grade(lock_call(), world(CURRENT, bx(D13, 5.0)))
    assert kind(g.lift) == cant(Reason.SCHEDULE_CHANGED)


def test_stream_no_baseline_wins_over_missing_rules() -> None:
    g = sgrade(CallContext(), lineups={**LINEUPS, "baseline": None})
    assert kind(g.lift) == cant(Reason.NO_BASELINE)  # confidence is the one that needs rules
    assert kind(g.confidence) == cant(Reason.MISSING_RULES)


def test_stream_missing_rules_win_over_a_missing_player() -> None:
    g = sgrade(sworld(*FULL, rules=False, players=()))
    assert kind(g.lift) == cant(Reason.MISSING_RULES)


def test_stream_missing_player_wins_over_a_missing_box_score() -> None:
    g = sgrade(sworld(players=(A,)))  # F and G aren't players, and no rows exist
    assert kind(g.lift) == cant(Reason.MISSING_PLAYER)


def test_stream_unreadable_lineup_wins_over_a_null_baseline() -> None:
    bad = {"no_move": lines(B=[S1]), "engine": "oops", "baseline": None}
    g = sgrade(sworld(*FULL), lineups=bad)
    assert kind(g.lift) == cant(Reason.UNREADABLE)


def test_odds_no_matchup_wins_over_no_winner_yet() -> None:
    g = grade(odds_call(), owld(None, opponent=False))  # one team only, and no winner
    assert kind(g.lift) == cant(Reason.NO_MATCHUP)


# ================================================================================ REVIEW FIXES


# ---- 5: "not a points league" (ADR 0041 "Points"): after missing rules, before missing player

CATEGORIES = dict(rules_found=True, points_league=False)


def test_a_categories_league_is_not_a_points_league_for_a_result_that_needs_points() -> None:
    ctx = CallContext(existing_players=frozenset({PLAYER}), **CATEGORIES)  # type: ignore[arg-type]
    g = grade(lock_call(), ctx)  # the choices differ: both results need points
    assert kind(g.lift) == cant(Reason.NOT_POINTS)
    assert kind(g.confidence) == cant(Reason.NOT_POINTS)
    # Matching choices: lift is 0 and needs no points, confidence does.
    same = grade(lock_call("lock", "lock"), ctx)
    assert (same.lift.status, same.lift.value) == (Status.SCORED, 0.0)
    assert kind(same.confidence) == cant(Reason.NOT_POINTS)


def test_lock_not_a_points_league_comes_after_mismatch_and_rules_before_player() -> None:
    # Replay mismatch (saved 99 against a replay of 20) comes first.
    mismatch = grade(lock_call(wait=99.0), CallContext(**CATEGORIES))  # type: ignore[arg-type]
    assert kind(mismatch.lift) == cant(Reason.REPLAY_MISMATCH)
    # Missing rules come first: no rules at all is never "not a points league".
    none = grade(lock_call(), CallContext(rules_found=False, points_league=False))
    assert kind(none.lift) == cant(Reason.MISSING_RULES)
    # And it comes before a missing player (the player isn't in `existing_players`).
    nobody = grade(lock_call(), CallContext(**CATEGORIES))  # type: ignore[arg-type]
    assert kind(nobody.lift) == cant(Reason.NOT_POINTS)


def test_streaming_not_a_points_league_needs_points_only_where_the_lineups_differ() -> None:
    ctx = CallContext(existing_players=frozenset({A, B, F, G}), **CATEGORIES)  # type: ignore[arg-type]
    g = sgrade(ctx)
    assert kind(g.lift) == cant(Reason.NOT_POINTS)
    assert kind(g.confidence) == cant(Reason.NOT_POINTS)
    # Identical lineups need no rules at all, so they are 0 even here, confidence included.
    same = {"no_move": LINEUPS["engine"], "engine": LINEUPS["engine"],
            "baseline": LINEUPS["engine"]}  # fmt: skip
    g = sgrade(ctx, lineups=same)
    assert (g.lift.status, g.lift.value) == (Status.SCORED, 0.0)
    assert (g.confidence.status, g.confidence.value) == (Status.SCORED, 0.0)
    # Order: missing rules, then not a points league, then missing player.
    assert kind(sgrade(CallContext(rules_found=False, points_league=False)).lift) == cant(
        Reason.MISSING_RULES
    )
    assert kind(sgrade(CallContext(**CATEGORIES)).lift) == cant(Reason.NOT_POINTS)  # type: ignore[arg-type]


# ---- 7: a huge saved number is unreadable, never a crash


@pytest.mark.parametrize("field", ["value_of_waiting", "mean"])
def test_a_huge_saved_integer_is_an_unreadable_call_where_it_is_needed(field: str) -> None:
    huge = 10**400
    if field == "value_of_waiting":
        call = lock_call(wait=huge)
        same = lock_call("lock", "lock", wait=huge)
    else:
        bad = ((D12, huge, 0.0, 1.0), (D14, 10.0, 0.0, 1.0))
        call = lock_call(upcoming=bad)
        same = lock_call("lock", "lock", upcoming=bad)
    ctx = world(CURRENT, bx(D12, 12.0))
    g = grade(call, ctx)
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)
    g = grade(same, ctx)  # matching choices: lift needs nothing else, confidence needs the value
    assert (g.lift.status, g.lift.value) == (Status.SCORED, 0.0)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)


# ---- 9: a choice is the first move's action, nothing else

BAD_MOVES = {
    "missing id": [{"action": "lock"}],
    "bad id": [{"action": "lock", "player_id": "nope"}],
    "bad second move": [{"action": "lock", "player_id": str(PLAYER)}, "junk"],
}


@pytest.mark.parametrize("name", list(BAD_MOVES))
def test_a_bad_id_or_later_move_never_makes_a_lock_choice_unreadable(name: str) -> None:
    bad = {"text": "x", "moves": BAD_MOVES[name]}
    ctx = world(CURRENT, bx(D12, 12.0))
    # Matching choices (both LOCK): lift 0 and the choices are known to be the same.
    both = replace(lock_call("lock", "lock"), claim=bad, baseline_call=bad)
    g = grade(both, ctx)
    assert (g.lift.status, g.lift.value, g.differ) == (Status.SCORED, 0.0, False)
    # Confidence: the replay locks D12 (12 >= V(D14) = 10), so waiting = 12; LOCK's current
    # game is 25. Waiting scored no more than the current game: y = 1.
    assert (g.confidence.status, g.confidence.value) == (Status.SCORED, 1.0)
    # Different choices (LOCK with the bad move, PASS properly): lift = current - waiting
    # = 25 - 12 = 13.
    differ = replace(lock_call("lock", "pass"), claim=bad)
    g = grade(differ, ctx)
    assert (g.lift.value, g.lift.engine, g.lift.other, g.differ) == (13.0, 25.0, 12.0, True)
    assert g.confidence.value == 1.0
    # The same for the baseline side: PASS properly, LOCK with the bad move: 12 - 25 = -13.
    flipped = replace(lock_call("pass", "lock"), baseline_call=bad)
    assert grade(flipped, ctx).lift.value == -13.0


# ---- 10: an odds key's date must be a real YYYY-MM-DD date


@pytest.mark.parametrize("day", ["", "not-a-date", "2026-13-45", "2026-02-30", "20261109",
                                 "2026-W45-1", "2026-11-9", " 2026-11-09"])  # fmt: skip
def test_an_odds_key_with_an_invalid_date_is_an_unreadable_call(day: str) -> None:
    g = grade(odds_call(day=day), owld("home", "home"))
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)
    ok = grade(odds_call(day="2026-11-09"), owld("home", "home"))
    assert ok.lift.status is Status.SCORED  # 0.25 - (0.7 - 1)^2 = 0.16


@pytest.mark.parametrize("bad_first", [True, False])
@pytest.mark.parametrize("day", ["", "not-a-date", "2026-13-45", "20261109"])
def test_an_unreadable_odds_key_is_its_own_headline_call_in_either_save_order(
    day: str, bad_first: bool
) -> None:
    early, late = CREATED, CREATED + timedelta(days=1)
    bad = odds_call(day=day, created=early if bad_first else late)
    good = odds_call(day="2026-11-09", created=late if bad_first else early)
    heads, repeats = headline_calls([bad, good] if bad_first else [good, bad])
    assert {h.key for h in heads} == {bad.key, good.key}
    assert repeats == []


# ---- weeks: a key's week is 1 or higher in the digits 0-9 with no leading zero


BAD_KEY_WEEKS = ["0", "04", "\u0664"]  # zero, a leading zero, an Arabic-Indic 4


@pytest.mark.parametrize("week", BAD_KEY_WEEKS)
def test_an_odds_key_with_a_bad_week_is_an_unreadable_call(week: str) -> None:
    bad = replace(odds_call(), key=f"matchup_odds:{week}:2026-11-09")  # detail.week stays 4
    g = grade(bad, owld("home", "home"))
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)
    assert grade(odds_call(), owld("home", "home")).lift.status is Status.SCORED  # week 4 reads


@pytest.mark.parametrize("week", BAD_KEY_WEEKS)
def test_a_streaming_key_with_a_bad_week_is_an_unreadable_call(week: str) -> None:
    g = sgrade(sworld(*FULL), key=f"stream:{week}:{F}:{B}")  # detail.week stays 4
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)
    assert sgrade(sworld(*FULL)).lift.status is Status.SCORED  # week 4 reads


@pytest.mark.parametrize("bad_first", [True, False])
@pytest.mark.parametrize("week", ["04", "\u0664"])
def test_a_lookalike_week_key_never_makes_the_valid_call_a_repeat(
    week: str, bad_first: bool
) -> None:
    early, late = CREATED, CREATED + timedelta(days=1)
    when = (early, late) if bad_first else (late, early)
    odds_bad = replace(odds_call(created=when[0]), key=f"matchup_odds:{week}:2026-11-09")
    odds_good = odds_call(created=when[1])
    heads, repeats = headline_calls([odds_bad, odds_good])
    assert {h.key for h in heads} == {odds_bad.key, odds_good.key}
    assert repeats == []
    a, d = UUID(int=11), UUID(int=12)
    s_bad = stream_call(a, d, created=when[0], key=f"stream:{week}:{a}:{d}")
    s_good = stream_call(a, d, created=when[1])
    heads, repeats = headline_calls([s_bad, s_good])
    assert {h.key for h in heads} == {s_bad.key, s_good.key}
    assert repeats == []


@pytest.mark.parametrize("week", [0, -1])
def test_a_saved_week_below_one_is_an_unreadable_call(week: int) -> None:
    lock = lock_call(detail={"week": week, "latest_game_date": D10.isoformat(),
                             "value_of_waiting": 20.0, "upcoming": games(*TWO)})  # fmt: skip
    g = grade(lock, world(CURRENT, bx(D12, 12.0)))
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)
    g = grade(odds_call(detail={"week": week}), owld("home", "home"))
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert saved_week(odds_call(detail={"week": 1})) == 1
    assert saved_week(odds_call(detail={"week": week})) is None


# ---- 11: an unreadable call is checked before missing rules in streaming


def test_stream_unreadable_inputs_win_over_missing_rules() -> None:
    g = sgrade(sworld(*FULL, rules=False), inputs={})  # the lineups differ
    assert kind(g.lift) == cant(Reason.UNREADABLE)
    assert kind(g.confidence) == cant(Reason.UNREADABLE)


# ---- 12: totals that differ by less than a billionth are equal


def test_streaming_totals_closer_than_a_billionth_are_equal_so_y_is_0() -> None:
    # Engine alone F: 10 + 5.0000000005 = 15.0000000005. No move alone B: 10 + 5 = 15.
    # The engine is ahead by 5e-10, under EPSILON (1e-9) but not 0 after the additions.
    close = sworld(pts(F, S1, 10.0), pts(F, S2, 5.0000000005), pts(B, S1, 10.0),
                   pts(B, S2, 5.0), pts(G, S1, 12.0))  # fmt: skip
    g = sgrade(close)
    assert g.confidence.engine is not None
    assert g.confidence.other is not None
    gap = g.confidence.engine - g.confidence.other
    assert 0 < gap < 1e-9
    assert g.confidence.value == 0.0
    # Just over a billionth ahead still counts: 10 + 5.000000003 - 15 = 3e-9 > 1e-9.
    ahead = sworld(pts(F, S1, 10.0), pts(F, S2, 5.000000003), pts(B, S1, 10.0),
                   pts(B, S2, 5.0), pts(G, S1, 12.0))  # fmt: skip
    assert sgrade(ahead).confidence.value == 1.0


# --------------------------------------------------------------------------- AI calls (ADR 0046)


def ai(call: SavedCall, setup: str = "brain-a", day: date = D10) -> SavedCall:
    """The same move as `call`, logged by an AI setup under its own key."""
    return replace(
        call, id=UUID(int=call.id.int + 1), key=ai_key(setup, day, call.key)
    )  # fmt: skip


def test_an_ai_call_and_its_engine_twin_are_never_counted_together() -> None:
    a, d = UUID(int=41), UUID(int=42)
    engine = stream_call(a, d)
    twin = ai(engine)
    heads, repeats = headline_calls([twin, engine])
    assert ([c.key for c in heads], repeats) == ([engine.key], [])  # the engine's pass only
    heads, repeats = headline_calls([twin, engine], "brain-a")
    assert ([c.key for c in heads], repeats) == ([twin.key], [])  # the AI setup's pass only


def test_an_ai_move_counts_once_a_week_whatever_the_report_date() -> None:
    a, d = UUID(int=43), UUID(int=44)
    first = ai(stream_call(a, d, created=CREATED), day=D10)
    again = ai(stream_call(a, d, created=CREATED + timedelta(days=2)), day=D12)
    heads, repeats = headline_calls([again, first], "brain-a")
    assert [c.key for c in heads] == [first.key]  # the first row, not the later report's
    assert [c.key for c in repeats] == [again.key]


def test_each_ai_setup_is_graded_alone() -> None:
    a, d = UUID(int=45), UUID(int=46)
    base = stream_call(a, d)
    mine, theirs = ai(base, "brain-a"), ai(base, "brain-b")
    assert [c.key for c in headline_calls([mine, theirs], "brain-a")[0]] == [mine.key]
    assert [c.key for c in headline_calls([mine, theirs], "brain-b")[0]] == [theirs.key]


@pytest.mark.parametrize(
    "key",
    [
        "ai:brain-a:2026-11-10",  # no engine key
        "ai::2026-11-10:stream:4:x:y",  # no setup
        "ai:brain-a:not-a-date:stream:4:x:y",  # no date
        "ai:brain-a:2026-11-1:stream:4:x:y",  # a date not written the one way
    ],
)
def test_a_malformed_ai_key_is_its_own_headline_call(key: str) -> None:
    a, d1, d2 = UUID(int=47), UUID(int=48), UUID(int=49)
    broken = replace(stream_call(a, d1), key=key)
    good = ai(stream_call(a, d2))
    heads, repeats = headline_calls([broken, good], "brain-a")
    assert repeats == []  # nothing is guessed into the good call's group
    assert len(heads) == (2 if key.split(":")[1] == "brain-a" else 1)


def test_ai_key_puts_the_setup_and_date_before_the_engine_key() -> None:
    assert ai_key("brain-a", D10, "stream:4:x:y") == "ai:brain-a:2026-11-10:stream:4:x:y"


@pytest.mark.parametrize("setup", ["", "brain:a"])
def test_ai_key_rejects_a_setup_that_would_break_the_key(setup: str) -> None:
    with pytest.raises(ValueError, match="AI setup"):
        ai_key(setup, D10, "stream:4:x:y")
