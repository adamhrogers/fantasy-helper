# ADR 0071: In the chat, Carter makes its own call before it reads what you think

**Status:** Accepted · 2026-12-31 · builds on ADR 0068 (what the chat can look up), ADR 0067 (Claude's own add, made the same way), ADR 0047 (the attempt log) and ADR 0013 (takes); step 2 of the chat (M4b). Nothing in the app reaches it yet

## Decision

The agent is called **Carter** (Adam, 2026-12-31). One message goes through these steps (`pipeline/chat.py`):

1. **The message is saved**, before anything is asked.
2. **It is sorted** by a small call to Claude into one of ten kinds (an add, who to add, who to drop, who to start, a trade, a player, my league, other basketball talk, off topic) and the names of the players. Only the kind and the names go on, so no opinion can slip through.
3. **Code gathers the facts** with ADR 0068's read-only tools and writes a neutral question, such as "Compare adding Player X with standing pat."
4. **Carter makes its own call** from that question and those facts. It has not seen the message or the takes. The call is saved.
5. **Carter answers.** Now it gets the message, the user's takes on those players, and its own first call. It gives the case for, the case against and its own call, and says whether it agrees.

A message that goes on about the same subject keeps the question, the facts and the first call, so it costs two calls and not three. A player who comes up later gets his facts added. When the talk comes to a decision the question didn't cover ("so should I add him?"), it gets a new question and a new first call, and only the answer hears what was said before. After six hours the facts are too old, and it starts again.

The rules it follows:

- **It may change its mind, but not quietly.** A choice that isn't the one it last made has to come with what changed it, going back to the first one included. The first call stays as it was.
- **Every sentence points at facts.** A sentence with a number that wasn't given, a fact that doesn't exist or a player it was told nothing about is refused, by the same checks as ADR 0067. It gets one more try with its mistakes listed. After that the facts are shown without an opinion.
- **It asks back rather than guess**, for free: a name that fits nobody or more than one player, a player to give up who isn't on the user's team, or more than four players on a side.
- **What the user says is a fact marked "You said"**, so Carter can lean on it but has to say it came from them.
- **Adds go in the registry, and nothing else does.** For "should I add him" and "who should I add", the first call gets a row, and a change of mind gets another. Both are logged before the next game of anyone on offer. The baseline is what the numbers alone would do with the same players: the best add for the least drop, when that gains anything. The expected value is that same rest of season gain, worked out by code. An add with nobody to drop for him, or a player without a rest of season number, isn't logged, because the gain can't be worked out. Drops, starts and trades are talked about, not logged, because nothing can grade them yet. The user's opinions never go in the registry.
- **It has its own limits:** 75 cents a day and $15 a month (`FH_CHAT_DAY_LIMIT_USD`, `FH_CHAT_MONTH_LIMIT_USD`), apart from the morning report's $1. What is left is the most one message may cost, worst case included. Every attempt is in the attempt log, under the purpose `chat`.
- **One message at a time**, so two can't both spend the last of the limit. The same message sent again gives back its saved answer.
- **Saved turns are never rewritten** (`chat_turns`, migration 0020). A trigger refuses to change the message, a question or first call once saved, or anything after the turn is over. They are backed up and hidden from the read-only login, like takes.
- **A belief about a player is only offered as a take.** Nothing is saved unless the user says so.

## What is sent out

The message, the takes on the players discussed, and that league's facts (player, team and opponent names, numbers, news) go to Anthropic, and to LangSmith, which traces every call. The logs hold kinds and counts only.

## Why

- Adam asked for a teammate who thinks for itself and isn't a yes man. A model that has read "I love this guy" leans that way, and telling it not to isn't enough. Not showing it is.
- Two calls on record, and what the numbers said, are what a scoreboard of Adam, Carter and the numbers needs.

## Rejected

- **Letting Claude pick its own lookups.** It is the usual way to build a chat, but each lookup is another paid call, the cost of a question can't be known ahead, and it could look up something that shows the user's opinion before its own call. The list of kinds is the price: a question that fits none gets the league's basics.
- **One call that is told to decide first and then read the message.** It has read the message by then.
- **Showing only the answer that agrees with the numbers, or adding rules on when it may disagree.** That is the chat Adam turned down.
- **Streaming the answer.** It is checked whole before anyone sees it.

## Consequences

- A new question is three calls to Claude: roughly 5 to 7 cents, an estimate until real ones are measured. A follow-up is 2 to 4.
- No check sees a wrong claim made in words alone, so each sentence is shown with its facts.
- It is tested with a pretend Claude only. How good its reasoning is, nobody knows yet.
- `fh brain chat` is the only way in until the app has a tab. It is paid, asks first, and only Adam runs it.
- A chat's calls are not graded yet, like ADR 0067's.
