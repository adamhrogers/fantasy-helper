"""The made-up path can't carry real league data: no name from the recorded real responses, and
no id that isn't plainly made up, appears in the prompt."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

from fantasy_helper.brain.bad_drafts import SHEETS
from fantasy_helper.brain.draft import draft_prompt, made_up_request

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "recorded"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _names(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if "name" in str(key).lower() and isinstance(value, str) and len(value) >= 5:
                yield value
            yield from _names(value)
    elif isinstance(node, list):
        for value in node:
            yield from _names(value)


def real_names() -> set[str]:
    found: set[str] = set()
    for path in RECORDED.rglob("*.json"):
        if path.name == "manifest.json" or path.parts[-2] == "brain":
            continue
        found |= set(_names(json.loads(path.read_text(encoding="utf-8"))))
    return found


def made_up_prompts() -> list[str]:
    """Every prompt the free and made-up paths can build: `fh brain draft`, the recording, and
    the bad-draft sheets (with the rewrite's problem list, which repeats nothing new)."""
    return [made_up_request("r").prompt] + [draft_prompt(make()).text for make in SHEETS.values()]


def test_no_real_name_reaches_a_made_up_prompt() -> None:
    names = real_names()
    assert len(names) > 100  # the recordings really were read
    for prompt in made_up_prompts():
        leaked = sorted(n for n in names if re.search(rf"\b{re.escape(n)}\b", prompt))
        assert leaked == [], f"{len(leaked)} real names in a made-up prompt"


def test_no_id_reaches_a_made_up_prompt() -> None:
    """The briefing names everything by placeholder: no sheet, league or player id at all."""
    for prompt in made_up_prompts():
        assert UUID.findall(prompt) == []
