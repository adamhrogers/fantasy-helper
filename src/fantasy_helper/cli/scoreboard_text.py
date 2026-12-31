"""The scoreboard (ADR 0075) as `fh report grades` prints it."""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.evaluation import scoreboard
from fantasy_helper.evaluation.scoreboard import AddScore, Mean, Score, Swap, Verdict, Whose
from fantasy_helper.evaluation.scoreboard_data import Board

COMPARED_WITH = {
    Whose.NUMBERS: "the simple choice, best season average",
    Whose.CARTER_DAILY: "the numbers' pick that morning",
    Whose.CARTER_CHAT: "the numbers, same players",
    Whose.CARTER_CHANGED: "the numbers, same players",
}


def lines(board: Board, now: datetime, *, every: bool = False) -> list[str]:
    through = "none yet" if board.boxes_through is None else f"{board.boxes_through:%Y-%m-%d}"
    out = [
        f"SCOREBOARD as of {now:%Y-%m-%d %H:%M} UTC, box scores through {through} (ADR 0075)",
        "Points of the player added less the player dropped. No combined winner: you choose when "
        "to add, the app's come every morning.",
    ]
    for whose in Whose:
        out += ["", *_side(board, whose, [s for s in board.adds if s.add.whose is whose])]
    if board.not_adds:
        out += ["", f"Saved add calls on nobody's side: {_reasons(board.not_adds)}"]
    out += ["", *_takes(board)]
    if every:
        out += ["", "EVERY ADD", *(_one(board, s) for s in board.adds)]
        out += ["", "EVERY TAKE", *_every_take(board)]
    return out


def _side(board: Board, whose: Whose, scores: Sequence[AddScore]) -> list[str]:
    left_out = board.left_out.get(whose, {})
    out = [f"{whose.value.upper()}: {len(scores)} adds"]
    if left_out:
        out.append(f"  left out: {_reasons(left_out)}")
    if not scores:
        return out
    groups = [("", scores)]
    if whose is Whose.YOU:
        first = board.numbers_since
        same = [
            s for s in scores if s.add.league_id in first and s.add.start >= first[s.add.league_id]
        ]
        groups = [
            ("all season, ", scores),
            ("since the numbers' first add in that league, ", same),
        ]
        out.append(f"  the app had named him that morning: {sum(s.add.suggested for s in scores)}")
    for label, some in groups:
        # Lock-in counts one game a week, so its first 7 days are in another unit: never mixed.
        for unit, lock_in in (("points in all", False), ("points a game, lock-in league", True)):
            in_unit = [s for s in some if s.add.lock_in is lock_in]
            if in_unit:
                week = scoreboard.line(in_unit, since=False)
                out += _line(f"{label}first 7 days, {unit}", week, whose)
        if some and whose is not Whose.CARTER_DAILY:
            since = scoreboard.line(some, since=True)
            out += _line(f"{label}since then, points a game", since, whose)
    return out


def _line(label: str, line: scoreboard.Line, whose: Whose) -> list[str]:
    if whose is Whose.CARTER_DAILY and line.lead is not None:  # no drop, so only the lead counts
        out = [f"  {label}, lead over {COMPARED_WITH[whose]}: {_mean(line.lead)}"]
    else:
        out = [f"  {label}: {_mean(line.mean)}"]
    if whose is not Whose.CARTER_DAILY and line.other is not None and line.lead is not None:
        out.append(f"    {COMPARED_WITH[whose]}: {_value(line.other)}; lead {_mean(line.lead)}")
    if line.missing:
        out.append(f"    not scored: {_reasons(line.missing)}")
    return out


def _value(mean: Mean) -> str:
    return "none" if mean.value is None else f"{mean.value:+.1f} over {mean.n}"


def _mean(mean: Mean) -> str:
    if mean.value is None:
        return "none yet"
    text = f"{_value(mean)} ({mean.ahead} above 0)"
    if mean.interval:
        text += f", 95% interval {mean.interval[0]:+.1f} to {mean.interval[1]:+.1f} (a rough guide)"
    return f"{text}, TOO EARLY TO TELL (under {scoreboard.ENOUGH})" if mean.early else text


def _reasons(counts: Mapping[scoreboard.Why, int] | Mapping[scoreboard.NoVerdict, int]) -> str:
    return ", ".join(f"{why.value} {n}" for why, n in sorted(counts.items()))


def _takes(board: Board) -> list[str]:
    out = [f"YOUR TAKES: {len(board.takes)}"]
    if board.take_league is not None:
        out.append(
            f"  points a game in {board.take_league}'s scoring, against the app's number then"
        )
    for label, over in (("finished", True), ("so far", False)):
        scores = [s for _, s in board.takes if s.over is over]
        if not scores:
            continue
        total = scoreboard.tally(scores)
        text = ", ".join(f"{v.value} {total.counts.get(v, 0)}" for v in Verdict)
        early = (
            f", TOO EARLY TO TELL (under {scoreboard.ENOUGH})"
            if total.n < scoreboard.ENOUGH
            else ""
        )
        out.append(f"  {label}: {text}{early}")
        if total.luck is not None:
            out.append(
                f"    luck check: the same takes on any player would have been right "
                f"{total.luck:.0%} of the time; yours {total.counts[Verdict.RIGHT] / total.n:.0%}"
            )
        if missing := Counter(s.why for s in scores if s.why is not None):
            out.append(f"    not scored: {_reasons(missing)}")
    return out


def _names(board: Board, swap: Swap) -> str:
    def name(pid: UUID) -> str:
        return board.names.get(pid, str(pid)[:8])

    if swap.added is None:
        return "stand pat"
    return f"add {name(swap.added)}" + (f", drop {name(swap.dropped)}" if swap.dropped else "")


def _score(score: Score) -> str:
    if score.value is None:
        return score.why.value if score.why else "none"
    return f"{score.value:+.1f}"


def _one(board: Board, s: AddScore) -> str:
    day = s.add.start.astimezone(NBA_TIMEZONE)
    text = (
        f"{day:%Y-%m-%d} | {s.add.whose.value} | {board.leagues[s.add.league_id].name} | "
        f"{_names(board, s.add.swap)}: 7 days {_score(s.week)}, since {_score(s.since)}"
    )
    if s.add.other and s.other_week and s.other_since:
        text += (
            f" | instead {_names(board, s.add.other)}: 7 days {_score(s.other_week)}, "
            f"since {_score(s.other_since)}"
        )
    return f"{text} | the app had named him" if s.add.suggested else text


def _every_take(board: Board) -> list[str]:
    out = []
    for saved, s in board.takes:
        take = saved.take
        way = {None: "no side", 1: "better", -1: "worse"}[
            None if take.direction is None else take.direction.sign
        ]
        result = s.verdict.value if s.verdict else s.why.value if s.why else "none"
        numbers = ""
        if s.expected is not None:
            actual = "" if s.actual is None else f", got {s.actual:.1f}"
            numbers = f" (app {s.expected:.1f}{actual}, {s.games} games)"
        sure = f", sure {take.conviction} of 5" if take.conviction else ""
        out.append(
            f"{take.created_at.astimezone(NBA_TIMEZONE):%Y-%m-%d} | {saved.player_name} | "
            f"{way}{sure} | {'final' if s.over else 'so far'}: {result}{numbers} | {take.text}"
        )
    return out
