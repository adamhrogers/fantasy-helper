# ADR 0059: The app opens on its last report, and the server is kept awake

**Status:** Accepted · 2026-12-28 · changes ADR 0009 (nothing from the API was kept on the phone) and builds on ADRs 0020 and 0029

## Decision
Opening the app shows a league in under 2 seconds, even when nobody has used it for hours.

- **The phone keeps the last report,** with the leagues and locks that go with it (`web/src/lib/saved.ts`). The next open draws it at once and replaces it when the server answers. A report from another day says so, and says it is updating.
- **It is shown only to someone this phone still holds a sign-in for.** Signing out, a sign-in that is over, or an account that isn't set up deletes it. A copy written by another version of the app is ignored.
- **The service worker is unchanged:** it still stores only the app's own files.
- **The app wakes the server first thing,** with a call to `/livez` while the sign-in is still being checked.
- **`fh serve` loads only the API** (`cli/entry.py`), and Cloud Run gives it a second CPU while it starts.
- **A free Google uptime check calls `/livez` every 5 minutes** (`scripts/gcp-setup.sh warm`, run once by Adam), so the server is rarely asleep.
- **The menu shows how long the open took** on that phone: until a league was drawn, and until it was up to date.
- **Every pull request that touches the app opens it and times it** (`web/e2e/open-time.spec.ts`, in the App check workflow): the built app, a slowed phone, the server awake, asleep, and with nothing saved. A league that takes over 2 seconds fails it.

## Why
Before this, the app showed "Loading…" until the sign-in was checked and three requests had all come back. Cloud Run stops the API when nobody uses it, so the first open after a while also waited for it to start.

Measured on 2026-12-28 on a development machine, with the built app on a slowed network (150 ms a trip, 1.6 Mbps) and a 4 times slower processor:

| Open | Before | Now: a league shown | Now: up to date |
|---|---|---|---|
| Server awake | 0.9 s | 0.3 s | 0.8 s |
| Server asleep, given 4 s to start | 4.9 s | 0.3 s | 4.5 s |

Starting `fh serve` on one core took 1.9 s and takes 0.9 s. The real start is slower, because Cloud Run also has to place the container. The 4 seconds is an assumption, not a production measurement.

## Rejected
- **Paying for an always-on server** (`--min-instances 1`): about $10 a month at list price, and a weak signal would still be slow.
- **Only keeping the server awake:** Google can stop an idle instance whenever it likes, so an open would sometimes still be slow.
- **Keeping API answers in the service worker:** it can't tell who is signed in, so it couldn't delete them at the right time.

## Consequences
- Someone holding the unlocked phone could already open the app. What is new is that a copy of the report sits in the app's own storage, beside the sign-in that was already there.
- For a moment, the first open of the morning shows yesterday's report, with the yellow line saying so.
- The first open after an app update has no copy to use, so it waits for the server.
