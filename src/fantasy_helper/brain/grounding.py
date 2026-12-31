"""Whether a sentence of Claude's rests on what it was given (ADRs 0067 and 0071): the facts it
points at exist, every number in it was given, and it names no player who wasn't.

What no check can see is a claim in words alone, so the app shows each sentence with its facts.
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping

from fantasy_helper.brain.guardrails import fold
from fantasy_helper.domain.picks import PickReason

_NUMBER = re.compile(r"(?<![A-Za-z\d.])\d+(?:\.\d+)?")


def numbers_in(text: str) -> set[float]:
    return {float(n) for n in _NUMBER.findall(text)}


class Grounding:
    """`given` is everything Claude was sent, and `facts` what it may point at. `known_players`:
    every player's name the database has, to catch one it wasn't given."""

    def __init__(
        self, given: str, facts: Mapping[str, str], *, known_players: Iterable[str]
    ) -> None:
        self._facts = facts
        self._numbers = numbers_in(given)
        names = fold(given).casefold()
        self._strangers = [
            n for k in known_players if (n := fold(k).casefold().strip()) and n not in names
        ]
        self.problems: Counter[str] = Counter()
        self.words: list[str] = []  # the same, for a second try
        self.loose = 0  # numbers that were given, but not in the facts a sentence points at

    def wrong(self, kind: str, words: str, times: int = 1) -> None:
        if times:
            self.problems[kind] += times
            self.words.append(words)

    def read(self, reason: PickReason) -> tuple[str, tuple[str, ...]]:
        """The sentence on one line, and the facts it points at, word for word."""
        cited = [self._facts[i] for i in dict.fromkeys(reason.facts) if i in self._facts]
        unknown = [i for i in reason.facts if i not in self._facts]
        self.wrong("unknown_fact", f"There is no fact {', '.join(unknown)}.", len(unknown))
        self.wrong("no_fact", f'No fact is listed for: "{reason.text}"', int(not reason.facts))
        said = numbers_in(reason.text)
        made_up = sorted(said - self._numbers)
        self.wrong("number", f"In no fact: {', '.join(f'{n:g}' for n in made_up)}.", len(made_up))
        self.loose += len((said & self._numbers) - numbers_in(" ".join(cited)))
        self.names(reason.text)
        return " ".join(reason.text.split()), tuple(cited)

    def names(self, text: str) -> None:
        folded = fold(text).casefold()
        named = [
            n
            for n in self._strangers
            if n in folded and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", folded)
        ]
        self.wrong("name", f"Nothing was given about {', '.join(named)}.", int(bool(named)))

    def found(self) -> dict[str, int]:
        return {kind: n for kind, n in sorted(self.problems.items()) if n}
