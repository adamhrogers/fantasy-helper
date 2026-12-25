# ADR 0044: Number checks use placeholders

**Status:** Accepted · 2026-11-30 · builds on ADR 0004 (code computes), 0015 (structured output) and 0043 (the AI chooses moves but can't change locks)

## Decision

The AI writer never types a number, a name or a team. It writes placeholders such as `{p1}` and `{p1.per_game}`, and code fills in the values from the fact sheet. The guardrails (`brain/guardrails.py`) reject anything typed instead.

- **The briefing** (`brain/briefing.py`) gives every player, team and fact a short ID. The prompt carries no league, sheet or player UUID.
- **Checks run in a fixed order:** the shape first (the schema, then lengths and counts, checked in code because the schema sent to Claude has no length or range limits; `method="json_schema"` still applies), then facts and numbers, then allowed moves. A draft with any problem is never filled.
- **Rejected, each counted by its own reason:**
  - `digit`: any typed numeral, in any script, checked before and after folding (so a Roman numeral counts).
  - `percent`: a percent sign or the word.
  - `number_word`: number words where practical ("two", "twice", "half", "a couple", "dozen", and ordinals from "third" on; "first" and "second" are left alone because they are also ordinary words).
  - `name`: a known name typed instead of its placeholder. A list of known names, passed in as plain data, also catches players who aren't on the sheet. Names that contain digits are only reachable by placeholder.
  - `placeholder`: a placeholder that isn't in the briefing.
  - `binding`: a fact placeholder that isn't about the player or team the sentence is about, so a correct number can't end up next to the wrong player. Loosened on 2026-12-24: in a card's own item, that card's facts may stand in a sentence that names nobody ("The gain is {m1.gain}"). It was the only reason the first real daily drafts were rejected in the league previewed that day, and the number can only be read as that card's. "Names nobody" covers the whole sentence: naming a player or team the fact isn't about, even after the number ("{m1.gain} is what {p4} brings"), is rejected. "You" may follow any of the card's facts, and may lead a move's ("{me} gain {m1.gain}"), but not a lock's, which are its player's. Each of the recap's scores is one fact that says whose points they are ("you 200.0, Rival Squad 310.0"), so it can't be handed to the wrong side. In a sentence that names anyone, it must have punctuation right before and after it, because "{p1} scored {recap.last_night}" would read as the player's. In a lock-in league the scores say what they are: last night's are "before locks", and the week's is the platform's own. The summary, other cards' facts and players' facts are as strict as before.
  - plus `shape`, `unknown_candidate`, `move`, `lock` and `missing_item` (ADR 0043).
- **One rewrite, from a fresh start.** A rejected draft gets at most one rewrite. It starts from the briefing plus the list of problems and never replays the earlier draft or its thinking. Each league gets at most 3 model attempts in all, counting the gateway's retry, within the existing time limits and the $1 limit. A3 adds no step deadline of its own: 3 attempts × 180 seconds is 9 minutes, under the 10-minute AI step.
- **Any failure falls back.** `run_writer` (`brain/graph.py`) never raises. A failed check, a failed call, a spending stop or an unexpected error gives the engine-only report with its reasons recorded. It logs a warning with the cost, attempts and rejection counts by reason, never names or league data.
- **Free bad-draft examples.** `brain/bad_drafts.py` holds hand-written drafts that each break one rule. `fh brain bad-drafts` runs them at no cost, and the unit tests run them too, along with hypothesis properties for the number checks.

## Why

- Code computes every number (ADR 0004). Placeholders make that checkable: if no number is typed, none can be made up or mis-copied.
- Filling by placeholder also binds each value to its subject, which a typed-number check alone can't do.
- A fresh rewrite costs a little more than continuing the conversation, but it can't carry an earlier mistake forward.

## Rejected

- **Let the AI type numbers and compare them to the sheet.** Rounding, units and "about" make matching fuzzy, and a right number next to the wrong player would pass.
- **Schema limits for lengths and ranges.** Claude's structured output doesn't support them, so they're checked in code.
- **More than one rewrite.** Each extra attempt costs money and time, and a draft that fails twice usually fails for a reason the prompt has to fix.

## Consequences

- **Known limit:** claims made in words, such as "much better", can't be checked. Some harmless number words will be rejected. We start strict and count rejections by reason to see what to loosen.
- `fh brain preview` runs the whole path on a saved weekly sheet from the database, read-only, and saves nothing. It's a paid call that Adam runs himself.
