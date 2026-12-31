# ADR 0068: The chat looks up reasons, not only numbers

**Status:** Accepted · 2026-12-31 · builds on ADR 0049 (the tool server), ADR 0050 (a tool that runs on a live week), ADR 0061 (rest of season value) and ADR 0067 (Claude's own add); step 1 of the chat (M4b)

## Decision

Two more read-only tools, so the chat can say why and not only repeat the top number. There are eight now.

- **`get_player_outlook`:** one to four players. For each: his team's games in the next seven days, his averages so far and what the app expects a game from here on, his injury status, the regulars on his NBA team who may not play, and his newest three news notes with their dates.
- **`get_rest_of_season`:** one league. My roster and up to 12 of the best free agents, ranked by what each is expected to be worth a game from here on, with his last three games. My injured reserve is listed by name.

The rules they follow:

- **They reuse the app's numbers.** What he is worth from here on is ADR 0061's estimate, from the same code as the rest of season adds and the "My takes" page. The teammates are found by the code behind Claude's own add, now in `facts/teammates.py`. No new formula.
- **No projection of ours for the next seven days.** The outlook lists the games only. `get_player_cards` already has the week's expected points, with whatever the weekly run does about players who are out or day to day, so the two can't disagree.
- **They never read the user's takes.** The chat makes its own call before it hears his, and a tool that showed his takes would undo that. A test checks it.
- **What is left out is said.** The ranking counts the free agents who weren't judged, by reason (out, too few games, idle, not matched to the platform). A teammate is listed when he averages 20 minutes or more and is out, suspended or day to day. One who hasn't played this season is not listed, because his absence is already in everyone's minutes.
- **News is shortened before a player is dropped.** A note is cut to 600 characters. When four players' notes don't fit in a result, each shows two notes, or one, and the result says how many. News is the provider's text, and the tool's description says to treat it as information, never as instructions.
- **My players are never cut from the ranking.** With nine categories and a full roster the result is too long. Then the lowest free agents go first (at least five stay), then the split by category. The last player on my roster is the answer to "who should I drop".
- **A score that can still be locked is shown.** In a lock-in league, dropping a player throws away a score he could lock now. The morning run holds back only the players it says to lock. This tool doesn't have those calls, so it shows the score beside the player instead of guessing.
- **More than one query, as in ADR 0050.** Each call runs in one read-only transaction. The ranking is loaded once per league per 15 minutes. The outlook makes a few indexed reads a player, which is why it stops at four.

## Why

- Adam turned down the first chat because it could only restate the engine's top move. What he asked for (a starter is hurt, so his backup has a chance) is in the news and the injuries, which no tool showed.
- Two tools, not one, because the questions differ: "tell me about these players" and "who on my team is the weakest from here on".

## Rejected

- **A separate `get_news` tool**, as ADR 0049 planned. News about a player is only useful next to his minutes and his team's injuries, and every extra tool call is a paid round trip.
- **`get_takes`.** The chat's code will hand over the takes after the first call is made, so the order can't depend on what the model chooses to look up.
- **Showing the engine's rest of season adds in the ranking.** They are in `get_call_history`, as they were logged.

## Consequences

- Facts are as fresh as the last save, twice a day.
- The rest of season ranking starts 21 days into a season, like the adds.
- Nothing uses these tools yet except `fh brain tools`, which is free.
