# Design principles

How the app and the reports look and read. Read this before you change `web/`, or the words in a report or a notification.

This describes the look approved on 2026-12-24: one screen per league, in `web/src/look/`. It replaces the Today and This Week tabs, so don't build on those. The exact colors and sizes are in the style sheets (`web/src/styles.css` and `web/src/look/look.css`).

## Less text, more picture

- **Show it before you write it.** Use a photo wherever a player appears, an icon for an action, and a graph or bar for a comparison.
- **The main screen answers "what do I do?".** Reasons open with a tap on the thing they explain. Everything else goes under More, including Carter's summary.
- **Bullets, not blocks of text.** A list of players or facts gets one bullet each, with at most one line above it.
- **Matches are silent, mismatches are loud.** Never say that our totals agree with ESPN or Sleeper. When they don't, show both numbers.
- **Warnings are one line** under the league's name, only when something needs care. A tap shows the rest.

## One screen per league

- The bar at the bottom has More, and beside it Carter when the chat is on.
- The league's real name is at the top, with its type under it ("ESPN Points", "Sleeper Lock-In"). The same name opens the league menu.
- What matters most in that kind of league goes first:

| League | Order |
|---|---|
| Points | The week's graph and the chance to win, moves, games left |
| Lock-in | The score from the locks tapped in the app, players to lock or wait on, players already locked (most points first), your earlier games you can still mark as locked, the opponent's locks |
| Categories | The count winning, losing and tied, then a bar for each category |

- Don't pair the two teams' players by rank. Adam dropped that section. Two teams next to each other, as in Last night, is fine.

## Colors and icons mean one thing

| Sign | Meaning |
|---|---|
| Blue | The user's team, and what the user said to Carter |
| Red, beside blue | The opponent |
| Green | Good: an add, ahead, winning a category |
| Red, beside green | Bad: a drop, behind, losing a category |
| Amber | Take care: a warning, a player to wait on, a player listed day to day, or a game with no open lineup slot |
| Red word beside a name | Listed out or suspended |
| Green up arrow, red down arrow on a photo | Add, drop |
| Lock, hourglass | Lock this game, wait for a later one |

- A category bar leans left and green when the user is winning it, right and red when losing. It gets longer and stronger as the lead grows.
- Color never carries the meaning alone. An icon, a position or a word says it too.
- Dark is the default, with a switch to light. Check both.

## Words

- Plain and short. Say what to do, then why.
- While a week is still going, a category is "winning", "losing" or "tied". "Won" and "lost" are only for a finished week.
- The agent is **Carter**, never Claude, wherever it speaks or picks. "Carter's pick" and "From the engine" are always told apart.
- What Carter says can always be opened to the facts behind it.
- Confidence is a word (low, medium, high), never a made-up percentage.
- When something is missing, say what and why. Don't leave a gap, a zero or a check mark.
- Dates and times are in the user's own time zone.
- A notification has counts only, never a player's or a league's name (ADR 0030).

## Built for a phone in one hand

- Design for the iPhone first. Keep clear of the notch and the home bar.
- Make anything tappable at least 44 px tall.
- Every control has a label a screen reader can say, and a picture's meaning is in that label.
- The app computes nothing that the server could. It places and words the numbers saved with the report (ADR 0054).
- Fonts and scripts come from the app itself. Only player photos come from outside, from the one host the content security policy allows.

## Before it's done

A player always has something in his circle (his photo, or his initials until it can be drawn), and everyone who played has a usual range. `npm run e2e` in `web/` opens the app and checks both on every league and tab.

Look at it on a phone-sized screen, in dark and light, with a long league name, a missing photo and a day with no data. The `verify` skill has made-up data for this.
