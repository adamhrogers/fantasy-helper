"""What the writer may say, as placeholders (M4 A3, ADR 0044).

The writer never types a number or a name. It types placeholders, and code fills them in:

- a subject: `{p1}` (a player), `{t1}` (the other team), `{me}` (you);
- a fact: `{p1.per_game}`, `{m1.gain}`, `{week}` and so on.

Each fact belongs to its subjects (`owners`). A fact about a player must follow that player's own
placeholder in the same sentence, so a right number can't end up next to the wrong player
(`guardrails` checks it). Sheet-wide facts have no owners, and neither do the recap's scores, which
say whose points they are in their own text.

A `Briefing` is built from one saved sheet, weekly or daily. It lists the subjects, the facts with
their display values, the moves the writer may keep, the engine's lock calls and the names it
must never type. `model_view` is what the prompt shows: every placeholder with its value, so the
writer knows what each one says.

It reads only the sheet and plain lists of names: no database.
"""

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import UUID

from fantasy_helper.domain.facts import (
    DailyFactSheet,
    FactLockChoice,
    FactMove,
    FactRecapMatchup,
    FactSheet,
    FactUpcomingGame,
    MoveChoiceError,
    SheetKind,
)

ME = "me"
RECAP_CANDIDATE = "recap"
WEEKLY_KEEP_LIMIT = 3  # a weekly draft may keep only the first few engine moves, in its order


class FactKind(StrEnum):
    VALUE = "value"  # filled from the sheet as it is
    STEP_GAIN = "step_gain"  # a move's gain at its place in the chosen order
    TOTAL_GAIN = "total_gain"  # the kept moves' gains added up
    SCORE = "score"  # both sides of a matchup, each with its name: "you 200.0, Rivals 310.0"


@dataclass(frozen=True)
class Subject:
    key: str  # "p1", "t1" or "me"
    name: str  # what the placeholder is filled with


@dataclass(frozen=True)
class Fact:
    key: str  # "p1.per_game": the placeholder without its braces
    value: str | None  # the filled text; None for gains, which depend on the chosen moves
    owners: frozenset[str] = frozenset()  # subject keys it must follow; empty: sheet-wide
    move: str | None = None  # a move's fact: only allowed when that move is kept
    kind: FactKind = FactKind.VALUE


@dataclass(frozen=True)
class MoveCard:
    id: str  # "m1"
    add: str  # the added player's subject key
    drop: str
    add_name: str
    drop_name: str
    games_added: int
    gain_alone: float  # the gain if made first, for the view


@dataclass(frozen=True)
class LockCard:
    id: str  # "l1", the writer's id for the call
    subject: str  # the player's subject key
    choice: FactLockChoice  # the engine's call, exactly as made


def number(value: float | int) -> str:
    """Display text for a number: integers as they are, others to one decimal."""
    if isinstance(value, int):
        return str(value)
    text = f"{value:.1f}"
    return "0.0" if text == "-0.0" else text


def percent(probability: float) -> str:
    return f"{round(probability * 100)}%"


@dataclass(frozen=True)
class Briefing:
    kind: SheetKind
    subjects: dict[str, Subject]
    facts: dict[str, Fact]
    moves: tuple[MoveCard, ...]  # the moves the writer may keep, in the engine's order
    locks: tuple[LockCard, ...]
    has_recap: bool
    engine_moves: tuple[FactMove, ...]  # the engine-only plan, for the fallback
    player_names: frozenset[str]  # every name the writer must not type (folded later)
    team_names: frozenset[str]
    team_codes: frozenset[str]
    _gains: Callable[[Sequence[str]], tuple[float, ...]] = field(repr=False)
    _sets: tuple[tuple[tuple[str, ...], float], ...] = ()  # daily: allowed sets, total gain
    min_gain: float | None = None  # daily: each step must add at least this

    def candidates(self) -> frozenset[str]:
        """The ids a draft item may point at."""
        ids = {m.id for m in self.moves} | {lock.id for lock in self.locks}
        if self.has_recap:
            ids.add(RECAP_CANDIDATE)
        return frozenset(ids)

    def step_gains(self, move_ids: Sequence[str]) -> tuple[float, ...]:
        """Each kept move's gain at its place in this order. Raises `MoveChoiceError` for a
        choice the sheet doesn't allow."""
        return self._gains(tuple(move_ids))

    def model_view(self) -> dict[str, Any]:
        """Every placeholder with what it says. The writer sees values and names here but types
        only the placeholders. A fact about someone says whose it is."""

        def shown(f: Fact) -> str:
            text = f.value if f.value is not None else _gain_note(f)
            if f.owners and not f.key.startswith(tuple(o + "." for o in f.owners)):
                text += " (about " + ", ".join("{" + o + "}" for o in sorted(f.owners)) + ")"
            return text

        def facts_of(prefix: str) -> dict[str, str]:
            return {
                "{" + f.key + "}": shown(f)
                for f in self.facts.values()
                if f.key.startswith(prefix + ".")
            }

        grouped = {*self.subjects, *(m.id for m in self.moves), *(lock.id for lock in self.locks)}
        subjects = [
            {"ref": "{" + s.key + "}", "name": s.name, "facts": facts_of(s.key)}
            for s in self.subjects.values()
        ]
        other = {
            "{" + f.key + "}": shown(f)
            for f in self.facts.values()
            if f.key.split(".")[0] not in grouped
        }
        moves = [
            {
                "id": m.id,
                "add": "{" + m.add + "}",
                "drop": "{" + m.drop + "}",
                "gain_if_made_first": number(m.gain_alone),
                "facts": facts_of(m.id),
            }
            for m in self.moves
        ]
        locks = [
            {"id": lock.id, "player": "{" + lock.subject + "}", "facts": facts_of(lock.id)}
            for lock in self.locks
        ]
        view: dict[str, Any] = {
            "kind": self.kind.value,
            "subjects": subjects,
            "facts": other,
            "moves": moves,
            "locks": locks,
            "recap": self.has_recap,
        }
        if self.kind is SheetKind.WEEKLY:
            view["move_rule"] = (
                f"keep the first moves in order (m1, then m2, ...), at most {len(self.moves)}"
            )
        elif self.moves:
            view["move_rule"] = (
                "keep one of the listed sets, in any order in which every step adds at least "
                + number(self.min_gain or 0.0)
            )
            view["move_sets"] = [
                {"moves": list(ids), "total_gain": number(gain)} for ids, gain in self._sets
            ]
        return view

    def model_view_json(self) -> str:
        return json.dumps(self.model_view(), indent=1, ensure_ascii=False)


def _gain_note(fact: Fact) -> str:
    if fact.kind is FactKind.TOTAL_GAIN:
        return "the kept moves' gains added up (filled in by code)"
    return "this move's gain at its place in your order (filled in by code)"


class _Builder:
    def __init__(self) -> None:
        self.subjects: dict[str, Subject] = {}
        self.facts: dict[str, Fact] = {}
        self._players: dict[UUID, str] = {}

    def player(self, player_id: UUID, name: str) -> str:
        if player_id not in self._players:
            key = f"p{len(self._players) + 1}"
            self._players[player_id] = key
            self.subjects[key] = Subject(key, name)
        return self._players[player_id]

    def team(self, name: str) -> str:
        for subject in self.subjects.values():
            if subject.key.startswith("t") and subject.name == name:
                return subject.key
        key = f"t{sum(1 for k in self.subjects if k.startswith('t')) + 1}"
        self.subjects[key] = Subject(key, name)
        return key

    def me(self) -> str:
        self.subjects.setdefault(ME, Subject(ME, "you"))
        return ME

    def fact(
        self,
        key: str,
        value: float | int | str | None,
        *owners: str,
        move: str | None = None,
        kind: FactKind = FactKind.VALUE,
    ) -> None:
        """Adds a fact once; a fact already there (the same player twice) keeps its first value.
        A missing value (None) adds nothing, unless the fact is a gain."""
        if key in self.facts or (value is None and kind in (FactKind.VALUE, FactKind.SCORE)):
            return
        text = value if isinstance(value, str) or value is None else number(value)
        self.facts[key] = Fact(key, text, frozenset(owners), move, kind)


def _lock_cards(b: _Builder, choices: Iterable[FactLockChoice]) -> tuple[LockCard, ...]:
    cards: list[LockCard] = []
    for n, choice in enumerate(choices, start=1):
        lid, subject = f"l{n}", b.player(choice.player_id, choice.player)
        b.fact(f"{lid}.call", choice.action.value)
        b.fact(f"{lid}.games_left", choice.games_left, subject)
        b.fact(f"{lid}.expected_value", choice.expected_value, subject)
        b.fact(f"{lid}.value_of_waiting", choice.value_of_waiting, subject)
        nxt: FactUpcomingGame | None = choice.upcoming[0] if choice.upcoming else None
        if nxt is not None:
            b.fact(f"{lid}.next_game", nxt.mean, subject)
        cards.append(LockCard(lid, subject, choice))
    return tuple(cards)


def _weekly(b: _Builder, sheet: FactSheet) -> tuple[tuple[MoveCard, ...], Callable[..., Any]]:
    b.fact("week", sheet.week)
    b.fact("games", sheet.games)
    if sheet.adds is not None:
        b.fact("adds.allowed", sheet.adds.allowed)
        b.fact("adds.left", sheet.adds.left)
    if (mu := sheet.matchup) is not None:
        me, them = b.me(), b.team(mu.opponent)
        b.fact("matchup.my_points", mu.my_points, me)
        b.fact("matchup.their_points", mu.their_points, them)
        b.fact("matchup.my_banked", mu.my_banked, me)
        b.fact("matchup.their_banked", mu.their_banked, them)
        if mu.win_probability is not None:
            b.fact("matchup.win_probability", percent(mu.win_probability), me)
    for p in (*sheet.my_players, *sheet.free_agents):
        key = b.player(p.player_id, p.name)
        b.fact(f"{key}.games", p.games, key)
        b.fact(f"{key}.started", p.started, key)
        b.fact(f"{key}.per_game", p.per_game, key)
        b.fact(f"{key}.value_over_replacement", p.value_over_replacement, key)
        b.fact(f"{key}.team", p.nba_team, key)
    kept = sheet.moves[:WEEKLY_KEEP_LIMIT]
    cards = _move_cards(b, [(f"m{n}", m) for n, m in enumerate(kept, start=1)])
    gains = {c.id: m.gain for c, m in zip(cards, kept, strict=True)}

    def step_gains(move_ids: tuple[str, ...]) -> tuple[float, ...]:
        expected = tuple(c.id for c in cards[: len(move_ids)])
        if move_ids != expected:
            raise MoveChoiceError(
                "a weekly draft keeps the engine's first moves in order: "
                + (", ".join(expected) if expected else "none")
            )
        return tuple(gains[mid] for mid in move_ids)

    return cards, step_gains


def _move_cards(b: _Builder, moves: Sequence[tuple[str, Any]]) -> tuple[MoveCard, ...]:
    cards: list[MoveCard] = []
    for mid, m in moves:
        add, drop = b.player(m.add, m.add_name), b.player(m.drop, m.drop_name)
        b.fact(f"{mid}.gain", None, add, drop, move=mid, kind=FactKind.STEP_GAIN)
        b.fact(f"{mid}.games_added", m.games_added, add, drop, move=mid)
        cards.append(MoveCard(mid, add, drop, m.add_name, m.drop_name, m.games_added, m.gain))
    if cards:
        b.fact("moves.total", None, kind=FactKind.TOTAL_GAIN)
    return tuple(cards)


def _scores(b: _Builder, mu: FactRecapMatchup) -> None:
    """The matchup's scores, each one fact that says whose points are whose, so no sentence can
    hand one side's points to the other. A lock-in league's follow its recap card: last night is
    game scores before locks, and a finished week is the platform's own final, never our count
    (only a check on it, ADR 0037). During the week there is no score to give (ADR 0069)."""

    def score(mine: float | None, theirs: float | None, note: str = "") -> str | None:
        if mine is None or theirs is None:
            return None
        return f"you {number(mine)}, {mu.opponent} {number(theirs)}{note}"

    night, week = (mu.me.day_points, mu.them.day_points), (mu.me.week_points, mu.them.week_points)
    night_note = week_note = ""
    if mu.mode == "lock_in":
        week = (mu.me.platform_week_points, mu.them.platform_week_points)
        night_note, week_note = " before locks", f" by {mu.platform or 'the platform'}'s standings"
    week_key = "recap.week_final" if mu.final else "recap.week_so_far"
    b.fact("recap.last_night", score(*night, night_note), kind=FactKind.SCORE)
    b.fact(week_key, score(*week, week_note), kind=FactKind.SCORE)


def _daily(b: _Builder, sheet: DailyFactSheet) -> tuple[MoveCard, ...]:
    b.fact("week", sheet.week)
    if sheet.adds is not None:
        b.fact("adds.allowed", sheet.adds.allowed)
        b.fact("adds.left", sheet.adds.left)
    if (recap := sheet.recap) is not None:
        b.fact("recap.games", recap.games)
        b.fact("recap.good_line", recap.good_line)
        if (mu := recap.matchup) is not None:
            b.me()
            b.team(mu.opponent)
            _scores(b, mu)
        groups = (
            recap.my_starters,
            recap.my_bench,
            recap.standouts,
            recap.beat,
            recap.missed,
            recap.expected_but_sat,
            tuple(p.player for p in recap.pickups),
        )
        for group in groups:
            for rp in group:
                key = b.player(rp.player_id, rp.name)
                if rp.played:
                    b.fact(f"{key}.last_night", rp.value, key)
                b.fact(f"{key}.expected", rp.expected, key)
                b.fact(f"{key}.team", rp.nba_team, key)
    for mp in sheet.move_players:
        key = b.player(mp.player_id, mp.name)
        b.fact(f"{key}.per_game", mp.per_game, key)
        b.fact(f"{key}.games", len(mp.games), key)
        b.fact(f"{key}.team", mp.nba_team, key)
    return _move_cards(b, [(m.id, m) for m in sheet.moves])


def _daily_sets(sheet: DailyFactSheet) -> tuple[tuple[tuple[str, ...], float], ...]:
    if sheet.no_move_points is None:
        return ()
    return tuple((s.move_ids, s.points - sheet.no_move_points) for s in sheet.move_sets)


def _sheet_team_names(sheet: FactSheet | DailyFactSheet) -> set[str]:
    names: set[str] = set()
    if isinstance(sheet, FactSheet):
        if sheet.matchup is not None:
            names.add(sheet.matchup.opponent)
        if sheet.head_to_head is not None:
            names.add(sheet.head_to_head.opponent)
        return names
    recap = sheet.recap
    if recap is None:
        return names
    if recap.matchup is not None:
        names |= {recap.matchup.opponent, recap.matchup.me.name, recap.matchup.them.name}
    for group in (recap.my_starters, recap.my_bench, recap.standouts, recap.beat, recap.missed):
        names |= {p.owner for p in group if p.owner and p.owner not in {"yours", "free agent"}}
    names |= {p.added_by for p in recap.pickups}
    return names


def _sheet_codes(sheet: FactSheet | DailyFactSheet) -> set[str]:
    if isinstance(sheet, FactSheet):
        players: Iterable[Any] = (*sheet.my_players, *sheet.free_agents, *sheet.without_games)
    else:
        recap = sheet.recap
        players = list[Any](sheet.move_players)
        if recap is not None:
            players += [*recap.my_starters, *recap.my_bench, *recap.standouts, *recap.beat]
            players += [*recap.missed, *recap.expected_but_sat]
    return {p.nba_team for p in players if p.nba_team}


def brief(
    sheet: FactSheet | DailyFactSheet,
    *,
    player_names: Iterable[str] = (),
    team_names: Iterable[str] = (),
    team_codes: Iterable[str] = (),
) -> Briefing:
    """The briefing for one sheet. The name lists are plain data the caller loads (every player
    and team it knows), so a player who isn't on the sheet can't be typed either."""
    b = _Builder()
    sets: tuple[tuple[tuple[str, ...], float], ...] = ()
    if isinstance(sheet, FactSheet):
        moves, gains = _weekly(b, sheet)
        locks: tuple[LockCard, ...] = ()
        engine: tuple[FactMove, ...] = sheet.moves
        has_recap = False
        sheet_players = {p.name for p in (*sheet.my_players, *sheet.free_agents)}
        sheet_players |= {p.name for p in sheet.without_games}
    else:
        locks = _lock_cards(b, sheet.lock_choices)
        moves = _daily(b, sheet)
        gains, engine = sheet.step_gains, sheet.engine_plan
        has_recap, sets = sheet.recap is not None, _daily_sets(sheet)
        sheet_players = set()
    # The prompts offer {me} on every sheet, not only those with a matchup (found in the first
    # real-data preview, 2026-12-10): added last, so a sheet that already has it keeps its order.
    b.me()
    sheet_players |= {s.name for k, s in b.subjects.items() if k.startswith("p")}
    sheet_players |= {m.add_name for m in engine} | {m.drop_name for m in engine}
    return Briefing(
        kind=SheetKind.WEEKLY if isinstance(sheet, FactSheet) else SheetKind.DAILY,
        subjects=b.subjects,
        facts=b.facts,
        moves=moves,
        locks=locks,
        has_recap=has_recap,
        engine_moves=engine,
        player_names=frozenset(n for n in (*sheet_players, *player_names) if n.strip()),
        team_names=frozenset(n for n in (*_sheet_team_names(sheet), *team_names) if n.strip()),
        team_codes=frozenset(c for c in (*_sheet_codes(sheet), *team_codes) if c.strip()),
        _gains=gains,
        _sets=sets,
        min_gain=None if isinstance(sheet, FactSheet) else sheet.min_gain,
    )
