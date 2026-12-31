# ADR 0013: Gradable takes: direction, horizon and conviction

**Status:** Accepted · 2026-10-19 · direction and conviction optional since 2026-12-29 (last update below)

## Decision
A take records a direction (will beat or trail projections), a horizon (7, 14 or 30 days), a conviction (1–5) and a one-line text. Takes are immutable; an edit creates a new take that supersedes the old one.

## Why
Code can grade every take against the projection snapshot from when it was made, without an LLM interpreting free text.

## Rejected
- **Free text only:** grading would depend on an LLM's reading of the claim.

## Update, 2026-12-25: how takes are stored

Built ahead of M5, so the chat's confirm step and M5's form share it. There is no screen yet.

- **One table, `takes`, that a trigger protects.** It refuses an edit and a delete. Two exceptions: when two records turn out to be one player, his takes move to the surviving record, and deleting a user deletes their takes.
- **A replacement is about the same player, by the same user, and a take is replaced at most once.** The database enforces all three, so the history of an opinion is a single line. An opinion about someone else is a new take.
- **The app makes the take's id** (`PUT /v1/takes/{id}`), so a double tap or a retry saves one take. The same id with different words is refused. The server sets the time, so no take can be backdated. `GET /v1/takes` lists all of the user's takes, the replaced ones included, each naming the take that replaced it.
- **Takes are private.** Each query is limited to the signed-in user, someone else's take looks the same as one that doesn't exist, and the read-only database login can't see the table (ADR 0032). They are in the nightly backup (ADR 0031).
- **Rejected:** `POST` with a server-made id (a retry would save the opinion twice); a "replaced" mark on the old take (that is an edit, and the link already says it); a delete route (a wrong take could be made to disappear before it's graded).

## Update, 2026-12-29: takes in your own words, for the rest of the season, and the page to write them

- **A take is a player and the user's own words.** The form asks "What's your take?" first. Which way it points and how sure the user is are optional, and sent as `null` when left out (leaving the field out of the request is refused). Adam found the first form too narrow: not every opinion is "better or worse". This changes the original decision, on purpose: a take without a direction can be read, by the user and later by the agent, but code can't grade it. The form says so. No model fills in a direction by itself.
- **A direction is against what the app expects of him from here on, and the form shows that number.** It used to say "projections" without showing any. ESPN's is a poor thing to argue with: it hardly moves once the season starts. Of 349 players, none had a different average on 2026-12-06 than on 2026-11-06, and 49 did by 2026-12-28, by about 0.1 in the 12 looked at (four pulls were compared). It still has Murray-Boyles at 9.2 points when he averages 11.4, so "better than projected" would be true of nearly any breakout. The app's estimate (ADR 0061) starts from the player's own games, so a take has to say more than what already happened. `GET /v1/players/{id}/numbers` gives it per stat, beside his average so far. With `league_id` of a points league (a lock-in league counts points too) it adds his fantasy points in that league's scoring, by the same estimate as the league's rest of season adds. The form asks for the league that is open. The take itself still belongs to no league. On the real box scores up to 2026-12-28, 503 players have an estimate, and 172 of them have no ESPN projection: they get the average of its lowest fifth among players who have played instead, as in ADR 0061. (The adds also count the league's own rostered players who haven't played, so the two can differ by a hair for these players.)

- **A take holds for 7, 14 or 30 days, or for the rest of the season.** Most of Adam's opinions are about a season ("he keeps this role"), and a 30 day take would have to be written again every month. `takes` has either `horizon_days` or `season`, never both and never neither (migration 0015). The server picks the season, the one whose next game is coming up, and refuses such a take when none is. It is up with the season's last scheduled game, read from the schedule, not stored.
- **"Rest of season" is sent as `horizon_days: null`, and leaving it out is refused,** so a forgotten field never turns into a season.
- **One box for the words,** claim and reason together. It may now be 1,000 characters, up from 280, still one line.
- **"My takes" is in the league menu,** because a take is about a player, in every league. It lists what the user thinks now, with replaced and finished takes behind a tap. A saved take can't be edited, so the button says "Change my mind" and saves a new one. `GET /v1/players?q=` finds a player by the start of any part of his name.
- **How a season take is graded isn't decided.** It belongs to the scoreboard. What the app expected on the day can be worked out again from the box scores and projections already saved, so nothing is lost by waiting.
- **Nothing reads takes yet.** The page says they don't change the report's advice.
- **Rejected:** making the player optional, for takes on a team or a strategy (worth doing if Adam wants it; every rule here hangs on the player); a very long number of days for a season (the end would be a guess); a separate reason beside the text (two boxes for one thought); a delete button for typos (a wrong take could be made to disappear before it's graded; replacing it is one tap).

## Update, 2026-12-31: how takes are graded (ADR 0075)

Every take, season long ones included, is graded on his fantasy points a game after it against the number the form showed. A replaced take counts up to the day it was replaced.
