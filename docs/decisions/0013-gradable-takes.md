# ADR 0013: Gradable takes: direction, horizon and conviction

**Status:** Accepted · 2026-10-19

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
