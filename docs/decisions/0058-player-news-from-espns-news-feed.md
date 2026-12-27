# ADR 0058: Player news comes from ESPN's news feed

**Status:** Accepted · 2026-12-25 · builds on ADRs 0014, 0018, 0021 and 0057

## Decision
- **The source is ESPN's public player news feed** (`site.api.espn.com/apis/fantasy/v2/games/fba/news/players`): no sign-in, one player a request, and the notes are RotoWire's. Only those notes are kept. Video clips and general columns (weekly rankings that name him among others) are left out.
- **The daily run fetches it,** after the leagues load and before their reports are built (`pipeline/news.py`). It asks only about a player whose newest note is later than the ones saved. ESPN's player list, already in the morning snapshot, gives that date.
- **Who:** every player ESPN lists, so the chat can answer about anyone. Players rostered in one of the user's leagues go first.
- **Raw first:** answers are saved to the raw store, 40 players to a file, and the table is filled from those files. An empty table fills itself again on the next run, so `player_news` isn't backed up.
- **`player_news`** (migration 0014) holds one row a note: headline, body, when it was published and changed, and when we first saw it. A correction replaces the note. Only this season's notes are kept.
- **It never stops a run,** and never reruns one. It stops asking when ESPN is down (3 failures in a row), when nobody's answer can be read (the first 20), or after 4 minutes (shared by every attempt at the run, 10 seconds an answer at most), keeps what it has, warns in the run's notification, and catches up the next morning.
- **The text is a stranger's.** It is data to quote, never instructions and never a source of numbers (rule 1).
- **The recorded fixture has no words in it,** only the shape, ids, dates and lengths: the text is RotoWire's and the repo is public. `fh fixtures record --news` records it, with no login.

## Why
A status ("out") doesn't say why, since when or until when, and that is what decides whether to hold, drop or pick up. The feed's first run also brings back this season's older notes, so a player's story doesn't start from today.

On 2026-12-25 the list's date matched the newest RotoWire note for all 603 players with news this season, so a feed without one counts as a change of format. A first run over those 603 took 66 seconds and saved 9,743 notes, about 440 characters each (14 MB of raw files). After that only players with something new are asked about: about 66 in a day, on Christmas.

## Rejected
- **Only rostered and projected players.** It was the first plan and saves about 40 seconds, once. The chat will be asked about anyone.
- **Fetching it in the snapshot job.** That job runs without the database, and who to ask about is in the database.
- **Asking about every player every day.** About 1,100 requests, nearly all for nothing new.
- **RotoWire directly, or a paid feed.** The same notes, with a login or a bill.
- **Sleeper's short notes.** Already kept with each status change, but a few words with no reason or date.
- **Keeping each version of a corrected note.** The raw files have them.

## Consequences
- The endpoint is undocumented and can change or vanish. A new shape is refused and reported, not guessed at.
- Showing or selling RotoWire's words needs a right to them. Before a paid launch, that has to be settled, as with player photos.
- The evening snapshot doesn't fetch news. An evening alert (M5) can call the same function.
