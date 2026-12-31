"""The question Carter gets, and its facts (ADR 0071).

Code picks the lookups from what the message asks (`ChatKind`), so a question costs the same number
of model calls whatever it needs to know. Each fact is one plain line with an id, because Carter's
sentences point at them and the app shows them. The words of the question come from here too, never
from the user, so nothing in it leans.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any
from uuid import UUID

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.chat import (
    STAND_PAT,
    ChatFact,
    ChatKind,
    ChatPlayer,
    ChatQuestion,
    ChatReading,
    Lookup,
    LookupRefusedError,
)
from fantasy_helper.domain.stats import Stat
from fantasy_helper.identity.names import normalize_name

MOST_NAMED = 4  # players one message can be about, on each side
CANDIDATES = 3  # who to add: this many from each list, the season's and the week's
DROPS = 3  # offered when the message names nobody to drop
TO_GO = 4  # who to drop: this many to choose from
AT_ONCE = 4  # players a lookup: what `get_player_outlook` takes, and what's never cut for length

_STATS = {
    Stat.MINUTES.value: "minutes",
    Stat.POINTS.value: "points",
    Stat.REBOUNDS.value: "rebounds",
    Stat.ASSISTS.value: "assists",
    Stat.STEALS.value: "steals",
    Stat.BLOCKS.value: "blocks",
    Stat.THREES_MADE.value: "threes",
    Stat.TURNOVERS.value: "turnovers",
    Stat.FIELD_GOALS_MADE.value: "field goals made",
    Stat.FIELD_GOALS_ATTEMPTED.value: "field goals tried",
    Stat.FREE_THROWS_MADE.value: "free throws made",
    Stat.FREE_THROWS_ATTEMPTED.value: "free throws tried",
    Stat.THREES_ATTEMPTED.value: "threes tried",
    "fantasy_points": "fantasy points",
}
_NOBODY: dict[str, Any] = {}


class WhoIsThatError(Exception):
    """A name that fits nobody, or nobody named where one is needed. The message goes to the user:
    it asks back."""


@dataclass
class _Facts:
    """Fact lines as they are gathered, numbered in order."""

    start: int = 1
    lines: list[ChatFact] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    def add(self, text: str) -> None:
        self.lines.append(ChatFact(f"F{self.start + len(self.lines)}", text))


def subject(question: ChatQuestion) -> str:
    """What is being discussed, for sorting the next message."""
    names = ", ".join(p.name for p in question.players)
    return f"{question.text} (players: {names})" if names else question.text


def gather(reading: ChatReading, look: Lookup, *, league_id: str) -> ChatQuestion:
    """The question a new subject comes to, with everything known about it."""
    return _Gatherer(look, league_id).question(reading)


def also(
    question: ChatQuestion, reading: ChatReading, look: Lookup, *, league_id: str
) -> ChatQuestion:
    """The same question with the facts about any player a later message brings in. Who there is to
    choose from stays the same. A name that fits nobody is left to the reply: it was said in
    passing."""
    g = _Gatherer(look, league_id)
    known = {str(p.player_id) for p in question.players}
    new = [p for p in g.mentioned([*reading.players, *reading.giving_up]) if p["id"] not in known]
    if not new:
        return question
    g.facts.start = len(question.facts) + 1
    g.league()
    season = g.season()
    people = g.players(_people(new, start=len(question.players) + 1), season)
    return ChatQuestion(
        kind=question.kind,
        text=question.text,
        players=(*question.players, *people),
        choices=question.choices,
        drops=question.drops,
        facts=(*question.facts, *g.facts.lines),
        missing=(*question.missing, *(m for m in g.facts.missing if m not in question.missing)),
        points=question.points,
    )


def _people(found: Sequence[Mapping[str, Any]], *, start: int = 1) -> tuple[ChatPlayer, ...]:
    return tuple(
        ChatPlayer(f"P{n}", UUID(p["id"]), p["name"]) for n, p in enumerate(found, start=start)
    )


class _Gatherer:
    def __init__(self, look: Lookup, league_id: str) -> None:
        self._look = look
        self._league = {"league_id": league_id}
        self.facts = _Facts()
        self.points = True

    def look(self, tool: str, what: str, **args: Any) -> dict[str, Any]:
        """One lookup. A refusal is kept as something not known, with the tool's reason."""
        try:
            return self._look(tool, {**self._league, **args})
        except LookupRefusedError as exc:
            self.facts.missing.append(f"{what} ({exc})")
            return _NOBODY

    # ------------------------------------------------------------------------------- the question

    def question(self, reading: ChatReading) -> ChatQuestion:
        kind = reading.kind
        taken: set[str] = set()  # named to be added, and on a team already
        if kind in {ChatKind.LEAGUE, ChatKind.TALK}:
            named, going = self.mentioned([*reading.players, *reading.giving_up]), []
        else:
            named, going = self.find(reading.players), self.find(reading.giving_up)
        if kind is ChatKind.ADD and not named:
            kind = ChatKind.WHO_TO_ADD
        if kind is ChatKind.START and len(named) < 2:
            kind = ChatKind.PLAYER if named else ChatKind.LEAGUE
        if kind is ChatKind.TRADE and not (named and going):
            raise WhoIsThatError("Who would you give up, and who would you get?")
        if kind is ChatKind.PLAYER and not (named or going):
            raise WhoIsThatError("Which player do you mean?")

        if kind.decides and going:
            held = self.cards(going)
            if others := [p for p in going if held[p["id"]].get("held_by") != "yours"]:
                who = _and([p["name"] for p in others])
                raise WhoIsThatError(f"I don't see {who} on your team. Who would you give up?")

        self.league()
        season = {} if kind is ChatKind.TALK else self.season()
        if kind is ChatKind.ADD:
            held = self.cards(named)
            taken = {p["id"] for p in named if held[p["id"]].get("held_by") != "free agent"}
            if len(taken) == len(named):
                # Not there to add: say who has him, and what to make of him.
                kind = ChatKind.PLAYER
        mine, free = season.get("my_players", []), season.get("free_agents", [])
        to_go = [p for p in reversed(mine) if p["engine_may_drop"]]
        incoming, drops, offered = list(named), list(going), [STAND_PAT]
        if kind is ChatKind.WHO_TO_ADD:
            week = self.look("get_free_agents", "this week's best free agents", limit=CANDIDATES)
            incoming = [*free[:CANDIDATES], *week.get("free_agents", [])]
            if not incoming:
                raise WhoIsThatError("I can't see any free agents in this league right now.")
            # By name, so the order says nothing about the numbers.
            incoming = sorted(_unique(incoming), key=lambda p: (p["name"], p["id"]))
        if kind in {ChatKind.ADD, ChatKind.WHO_TO_ADD}:
            drops = drops or to_go[:DROPS]
            if not drops:
                self.facts.missing.append("who could be dropped (nobody can be judged yet)")
        elif kind is ChatKind.WHO_TO_DROP:
            incoming = sorted(going or to_go[:TO_GO], key=lambda p: (p["name"], p["id"]))
            drops = []
            if not incoming:
                raise WhoIsThatError("I can't tell who could go yet. Who are you thinking of?")
        elif kind is ChatKind.PLAYER:
            incoming, drops, offered = [*named, *going], [], []
        elif kind is not ChatKind.TRADE:
            drops, offered = [], []

        incoming = _unique(incoming)
        drops = [p for p in _unique(drops) if p["id"] not in {i["id"] for i in incoming}]
        people = _people([*incoming, *drops])
        people = self.players(people, season)
        coming, leaving = people[: len(incoming)], people[len(incoming) :]
        if kind is ChatKind.ADD and coming and leaving:
            self.moves([p for p in coming if str(p.player_id) not in taken], leaving)
        if kind is not ChatKind.TALK:
            self.roster(season, skip={str(p.player_id) for p in people})
        if kind in {ChatKind.WHO_TO_ADD, ChatKind.WHO_TO_DROP, ChatKind.LEAGUE}:
            self.free_agents(season, skip={str(p.player_id) for p in people})

        choices: tuple[str, ...]
        if kind is ChatKind.TRADE:
            # One package or the other: the first player coming in stands for making the trade.
            choices = (coming[0].id, STAND_PAT)
        elif kind in {ChatKind.PLAYER, ChatKind.LEAGUE, ChatKind.TALK}:
            choices = ()
        else:
            choices = (*(p.id for p in coming if str(p.player_id) not in taken), *offered)
        names = [p.name for p in coming if kind is not ChatKind.ADD or p.id in choices]
        return ChatQuestion(
            kind=kind,
            text=_words(kind, names, [p.name for p in leaving], named_drop=bool(going)),
            players=people,
            choices=choices,
            drops=tuple(p.id for p in leaving) if choices and kind is not ChatKind.TRADE else (),
            facts=tuple(self.facts.lines),
            missing=tuple(self.facts.missing),
            points=self.points,
        )

    def find(self, names: Sequence[str]) -> list[dict[str, Any]]:
        """The player each name means, each player once. Asks back rather than guess."""
        if len(names) > MOST_NAMED:
            raise WhoIsThatError(
                f"I can weigh {MOST_NAMED} players at a time. Which ones matter most?"
            )
        found, lost, unclear = self._search(names)
        if unclear:
            name, fits = next(iter(unclear.items()))
            raise WhoIsThatError(f"Which {name} do you mean: {_or(fits)}?")
        if lost:
            raise WhoIsThatError(f"I can't find {_or(lost)}. Who do you mean?")
        return found

    def mentioned(self, names: Sequence[str]) -> list[dict[str, Any]]:
        """The same for players said in passing: one who can't be told is noted as not known."""
        found, lost, unclear = self._search(names[:MOST_NAMED])
        note = self.facts.missing.append
        if lost:
            note(f"facts about {_and(lost)} (the app has no such player)")
        for name, fits in unclear.items():
            note(f"facts about {name} (it could be {_or(fits)})")
        if left := names[MOST_NAMED:]:
            note(f"facts about {_and(left)} (too many players for one message)")
        return found

    def _search(
        self, names: Sequence[str]
    ) -> tuple[list[dict[str, Any]], list[str], dict[str, list[str]]]:
        """Who was found, the names that fit nobody, and those that fit more than one player."""
        if not names:
            return [], [], {}
        found, lost = [], []
        unclear: dict[str, list[str]] = {}
        for r in self._look("search_players", {"names": list(names)})["results"]:
            name, matches = r["query"], r["matches"]
            exact = [m for m in matches if normalize_name(m["name"]) == normalize_name(name)]
            fits = exact or matches
            if len(playing := [m for m in fits if m["team"]]) == 1:
                fits = playing  # the others are out of the league
            if not fits:
                lost.append(name)
            elif len(fits) > 1:
                unclear[name] = [
                    f"{m['name']} ({m['team'] or 'no team'})" for m in fits[:MOST_NAMED]
                ]
            else:
                found.append(fits[0])
        return _unique(found), lost, unclear

    def cards(self, players: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
        ids = [p["id"] for p in players]
        by_id: dict[str, dict[str, Any]] = {}
        for n in range(0, len(ids), AT_ONCE):
            found = self.look("get_player_cards", "who holds whom", player_ids=ids[n : n + AT_ONCE])
            by_id |= {c["id"]: c for c in found.get("players", [])}
        return {p["id"]: by_id.get(p["id"], {}) for p in players}

    # ---------------------------------------------------------------------------------- the facts

    def league(self) -> None:
        """The league's scoring, my week and my matchup."""
        found = self.look("get_league_context", "the league's week")
        scoring, week = found.get("scoring") or {}, found.get("week") or {}
        self.points = scoring.get("type") != "categories"
        if scoring:
            how = (
                ", ".join(f"{stat} {w:g}" for stat, w in scoring["points_per_stat"].items())
                if self.points
                else ", ".join(scoring["categories"])
            )
            kind = "points" if self.points else "categories"
            lineup = (found.get("rules") or {}).get("lineup")
            locks = (
                " Each player's one locked game counts each week." if lineup == "lock_in" else ""
            )
            extra = "".join(
                f" Bonus: {b['points']:g} for {b['at_least']:g} {_STATS.get(b['stat'], b['stat'])}."
                for b in scoring.get("bonuses", [])
            )
            self.facts.add(f"A {kind} league. Scoring: {how}.{extra}{locks}")
        if not week:
            return
        adds = week["adds"]
        left = "" if adds is None else f" Adds left: {adds['left']} of {adds['allowed']}."
        self.facts.add(
            f"Week {week['week']}, as saved {_moment(week['as_of'])}: your players have "
            f"{week['my_games_left']} games left, {week['my_startable_left']} of them in a "
            f"starting spot.{left}"
        )
        if (m := week["matchup"]) and m["my_expected"] is not None:
            banked = (
                f" Of that, already banked: you {m['my_banked']:g}, them {m['their_banked']:g}."
                if m["my_banked"] is not None and m["their_banked"] is not None
                else ""
            )
            chance = m["win_probability"]
            odds = "" if chance is None else f" Your chance to win: {round(chance * 100)}%."
            self.facts.add(
                f"Your matchup against {m['opponent']}, projected to finish: you "
                f"{m['my_expected']:g}, them {m['their_expected']:g}.{banked}{odds}"
            )

    def season(self) -> dict[str, Any]:
        """Everyone's rest of season value. A season too young to judge has none."""
        found = self.look("get_rest_of_season", "what everyone is worth from here on")
        if found:
            self.facts.add(
                f"Rest of season numbers are as of {_moment(found['as_of'])}, in {found['unit']}. "
                f"A usual player's single games swing by about "
                f"{found['one_game_usually_swings_by']:g} around his. "
                f"They don't count time missed to injury. The season ends "
                f"{_day(found['season_ends'])}."
            )
        return found

    def players(
        self, people: Sequence[ChatPlayer], season: Mapping[str, Any]
    ) -> tuple[ChatPlayer, ...]:
        """Gathers everything about each player, and says what each is worth a game."""
        if not people:
            return ()
        cards = self.cards([{"id": str(p.player_id)} for p in people])
        outlooks: dict[str, dict[str, Any]] = {}
        for n in range(0, len(people), AT_ONCE):
            ids = [str(p.player_id) for p in people[n : n + AT_ONCE]]
            found = self.look("get_player_outlook", "news and injuries", player_ids=ids)
            outlooks |= {o["id"]: o for o in found.get("players", [])}
        rows = {r["id"]: r for r in (*season.get("my_players", []), *season.get("free_agents", []))}
        judged = []
        for p in people:
            pid = str(p.player_id)
            expected = self.about(p.name, cards[pid], outlooks.get(pid, {}), rows.get(pid, {}))
            judged.append(replace(p, expected=expected))
        return tuple(judged)

    def about(
        self, name: str, card: Mapping[str, Any], look: Mapping[str, Any], row: Mapping[str, Any]
    ) -> float | None:
        add, unit = self.facts.add, "fantasy points" if self.points else "category score"
        if card:
            holder = card["held_by"]
            where = {
                "yours": "On your team.",
                "free agent": "A free agent.",
            }.get(holder, f"On the team {holder} in your league.")
            pos = "/".join(card["pos"]) or "no position listed"
            add(f"{name}, {card['team'] or 'no NBA team'}, {pos}. {where}")
        if look:
            status = look["status"]
            note = f" ({status['note']})" if status["note"] else ""
            add(f"{name}'s status: {status['status'].replace('_', ' ')}{note}.")
        week = card.get("this_week")
        if week and week["per_game"] is not None:
            add(
                f"{name} this week, as saved {_moment(week['as_of'])}: {week['games_left']} "
                f"games left, {week['per_game']:g} {unit} expected a game."
            )
        expected = row.get("expected_a_game")
        so_far = (look.get("average_so_far") or {}) if look else {}
        ahead = (look.get("expected_from_here_on") or {}) if look else {}
        if expected is None and self.points:
            expected = ahead.get("fantasy_points")
        if expected is not None:
            average = row.get("average_so_far", so_far.get("fantasy_points"))
            past = (
                ""
                if average is None
                else f" He has averaged {average:g} over "
                f"{_count(row.get('games', look.get('games_played', 0)), 'game')} this season."
            )
            add(f"{name} for the rest of the season: {expected:g} {unit} expected a game.{past}")
        if (lock := row.get("score_he_could_lock_now")) is not None:
            add(f"{name} has a score of {lock:g} that could be locked now. Dropping him loses it.")
        if so_far:
            add(f"{name} a game this season: {_line(so_far)}.")
        if ahead:
            add(f"{name} a game from here on, as expected: {_line(ahead)}.")
        if card.get("recent"):
            add(f"{name}'s last games, newest first: {'; '.join(map(_game, card['recent']))}.")
        if look:
            games = "; ".join(f"{_day(g[:10])} {g[11:]}" for g in look["next_games"])
            add(f"{name}'s next seven days: {games or 'no games'}.")
            for mate in look["teammates_who_may_not_play"]:
                note = f" ({mate['note']})" if mate["note"] else ""
                add(
                    f"{name}'s teammate {mate['name']}: {mate['status'].replace('_', ' ')}{note}, "
                    f"averages {mate['minutes_a_game']} minutes, team games missed in a row: "
                    f"{mate['games_missed_in_a_row']}."
                )
            for note in look["news"]:
                add(
                    f"News on {name}, {_day(note['date'])}: {note['headline'].rstrip('.')}. "
                    f"{note['text']}".rstrip()
                )
            if not look["news"]:
                add(f"News on {name}: none saved this season.")
        return expected

    def moves(self, coming: Sequence[ChatPlayer], leaving: Sequence[ChatPlayer]) -> None:
        """What each swap changes this week, where the engine can score one."""
        refused: dict[str, list[str]] = {}
        for add in coming:
            for drop in leaving:
                swap = f"{add.name} for {drop.name}"
                ids = {"add_id": str(add.player_id), "drop_id": str(drop.player_id)}
                try:
                    found = self._look("evaluate_move", {**self._league, "moves": [ids]})
                except LookupRefusedError as exc:
                    refused.setdefault(str(exc), []).append(swap)
                    continue
                move = found["moves"][0]
                self.facts.add(
                    f"{swap}, the rest of this week: {move['gain']:+g} points in your starting "
                    f"spots, {_added(move['games_added'])}."
                )
        for why, swaps in refused.items():
            self.facts.missing.append(f"what {', '.join(swaps)} changes this week ({why})")

    def roster(self, season: Mapping[str, Any], *, skip: set[str]) -> None:
        for row in season.get("my_players", []):
            if row["id"] not in skip:
                self.facts.add(f"Also on your team: {self.row(row)}")
        for row in season.get("my_ir", []):
            if row["id"] not in skip:
                self.facts.add(f"On your injured reserve: {row['name']}, {row['status']}.")

    def free_agents(self, season: Mapping[str, Any], *, skip: set[str]) -> None:
        for row in season.get("free_agents", []):
            if row["id"] not in skip:
                self.facts.add(f"Also a free agent: {self.row(row)}")
        if left := season.get("free_agents_not_judged"):
            why = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in left.items() if n)
            if why:
                self.facts.add(f"Free agents who weren't judged: {why}.")

    def row(self, row: Mapping[str, Any]) -> str:
        status = "" if row["status"] == "active" else f", {row['status'].replace('_', ' ')}"
        unit = "fantasy points" if self.points else "category score"
        return (
            f"{row['name']} ({'/'.join(row['pos'])}{status}), {row['expected_a_game']:g} {unit} "
            "expected a game from here on."
        )


def _words(
    kind: ChatKind,
    names: Sequence[str],
    leaving: Sequence[str],
    *,
    named_drop: bool,
) -> str:
    who = _or(names)
    match kind:
        case ChatKind.ADD:
            swap = f" and dropping {_or(leaving)}" if named_drop and leaving else ""
            return f"Compare adding {who}{swap} with standing pat."
        case ChatKind.WHO_TO_ADD:
            return (
                "Which of these free agents is the best one to add, or is it better to stand pat?"
            )
        case ChatKind.WHO_TO_DROP:
            return "Who on this team is the best one to drop, or is it better to keep everyone?"
        case ChatKind.START:
            return f"Who is the better one to play next: {who}?"
        case ChatKind.TRADE:
            return f"Compare trading {_and(leaving)} for {_and(names)} with standing pat."
        case ChatKind.PLAYER:
            return f"What should this team make of {_and(names)} from here on?"
        case ChatKind.LEAGUE:
            return "How is this team doing, and what matters most for it now?"
        case _:
            return "Basketball talk."


def _unique(players: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return list({p["id"]: p for p in reversed(players)}.values())[::-1]


def _or(names: Sequence[str]) -> str:
    return " or ".join(names)


def _and(names: Sequence[str]) -> str:
    return " and ".join(names)


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _added(games: int) -> str:
    if games == 0:
        return "the same number of games started"
    return f"{_count(abs(games), 'game')} {'more' if games > 0 else 'fewer'} started"


def _day(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day:%a %b} {day.day}"


def _moment(iso: str) -> str:
    at = datetime.fromisoformat(iso).astimezone(NBA_TIMEZONE)
    return f"{at:%a %b} {at.day}, {at:%I:%M %p} Eastern".replace(" 0", " ")


def _line(stats: Mapping[str, float]) -> str:
    return ", ".join(f"{v:g} {_STATS.get(k, k)}" for k, v in stats.items())


def _game(game: Mapping[str, Any]) -> str:
    if not game["played"]:
        return f"{_day(game['date'])} did not play"
    minutes = f" in {game['min']} min" if "min" in game else ""
    if "points" in game:
        return f"{_day(game['date'])} {game['points']:g} fantasy points{minutes}"
    stats = ", ".join(f"{v:g} {_STATS.get(k, k)}" for k, v in game.get("stats", {}).items())
    return f"{_day(game['date'])} {stats}{minutes}"
