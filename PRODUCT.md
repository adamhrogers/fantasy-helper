# Product principles

What Fantasy Helper is for, and the rules that decide what goes in it. Read this before you plan a feature or change what a report says. The build order is in [docs/roadmap.md](docs/roadmap.md), how things look is in [DESIGN.md](DESIGN.md), and the coding rules are in [CLAUDE.md](CLAUDE.md).

## What it is

A fantasy basketball assistant that says what to do, not just what happened. Every morning it sends specific moves to the phone, tuned to each league's own scoring and built on the user's own opinions of players. It grades every call it makes, all season, against a simple baseline.

It is for Adam first, then a few friends, then paying users for the 2027-28 season. It is also a portfolio case study, so the reasoning and the evidence are part of the product.

## Where it is going

The reports are the first deliverable, not the finish line. The goal is **a chat buddy** to talk to at any time about players, moves and opinions. It remembers what it's told, and the grading keeps it honest ([roadmap, "The buddy"](docs/roadmap.md#the-buddy-a-chat-you-can-talk-to-all-the-time-stated-2026-11-15-placement-proposed)).

- The buddy doesn't just agree. It says so when the facts point the other way.
- An opinion becomes a gradable take only after the user confirms it. The user's opinions never go in the call log. Carter's own adds do, made before it reads those opinions (ADR 0071).
- Reports will be shaped by each user later. Until then, keep building them from cards the app can draw without knowing each kind.

## Principles

1. **Code computes every number; models only argue.** The engine makes the candidate moves and their values. Claude picks among them, explains and challenges. A draft with a number that code didn't supply is rejected (ADRs 0004, 0043, 0044).
2. **Evidence over opinion.** Every call is saved before tip-off, never edited, and graded later against a baseline (ADR 0005).
3. **Each league by its own rules.** Scoring, slots, add limits and matchup dates come from the league's own settings, never from what a platform usually does (ADR 0022).
4. **A bad source stays contained.** ESPN's API is unofficial and will change. When it does, only `adapters/espn/` should need to change, and the other leagues still get their reports (ADR 0002).
5. **The report always arrives.** If Claude fails, costs too much or can't be traced, the engine's version goes out (ADRs 0039, 0044).
6. **Say what isn't known.** Missing data is shown as unknown, never as zero or "nothing to do". A small sample says it's small.
7. **Live data has context.** A game in progress isn't final, and a day only makes sense within its matchup week. If the data doesn't fit a rule, say so. Don't bend the rule until it fits.
8. **Advise, never act.** The app never changes a lineup, a roster or anything else on ESPN or Sleeper.
9. **Order matters, dates don't.** Milestones are done in order, with no shortcuts to hit a date.

## Before adding something

- Does it help someone make a decision in a league this week? If not, it needs a strong reason.
- Can it be graded later? If it can, save what grading will need from the first day, because a missed day can't be recovered.
- Does it make the morning report longer? Then say what comes off the main screen.
