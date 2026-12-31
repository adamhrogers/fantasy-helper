# ADR 0062: RatBall's daily file is saved outside the snapshot set

**Status:** Accepted · 2026-12-28 · supersedes ADR 0060 · builds on ADRs 0014 and 0028

## Decision
- **What:** one file a day that RatBall's owner made for this, fetched by the morning snapshot (06:17 Eastern). It holds RatBall's own projections and DARKO's for every player (516 on 2026-12-28), with minutes, makes and attempts, and the NBA's player ID. No login.
- **Its address is private.** It opens without a login and this repository is public, so Adam chose to keep it out (2026-12-28). It's the setting `FH_RATBALL_FILE_URL`, in Secret Manager as `fh-ratball-file-url`, and only the morning snapshot gets it. The secret needs a value before the change that mounts it is merged: Cloud Run won't deploy or start a job whose secret has none, so replace it, never just disable it. The manual GitHub snapshot only warns without it. It isn't in the saved file's details either.
- **The sign-in is gone.** The RatBall login, its client document, the daily run's step and `fh league ratball` from ADR 0060 are removed. They never saved anything.
- **It isn't one of the snapshot's datasets.** The daily and weekly runs start only when every dataset of the morning set saved (ADR 0028), and a failed one is retried for up to seven minutes. No report reads RatBall's file, so a bad morning there must not cost or delay one. It's saved after the daily run has been started, and a problem is a warning of its own.
- **Raw only.** The file goes to the private raw store as it came, under `ratball/daily_file`. It's checked first: the columns, at least 300 players a source, no player twice, player IDs and numbers that make sense, and a date from yesterday to tomorrow. Its download has a time and a size limit. A file that fails a check is still saved, and the phone hears.
- **The accuracy comparison lives in the lab,** a separate private repository that reads the saved files. The app loads RatBall or DARKO only if one proves better than what it uses.

- **ESPN's injury list is saved the same way** since 2026-12-31 (`pipeline/injuries.py`), morning and evening: it holds the date each player is expected back, which nothing else we save does. No report reads it until the dates are tested.

## Why
RatBall's owner answered on 2026-12-28: we can use the data, bulk collection shouldn't go through the MCP server, and this file is there for it. It's also simpler and covers free agents.

**DARKO predicts the next game. RatBall predicts the average over the rest of the season.** So they're never compared with each other. DARKO is tested against Sleeper's daily projections, RatBall against ESPN's season projections and plain season averages.

## Rejected
- **Making it a normal dataset.** An outage at RatBall would stop the morning report.
- **Loading it into `projection_rows` now.** Nothing in the app would use it.
- **Saving it in the evening too.** Adam chose once a day (2026-12-28), taking it that the file changes once a day. If it turns out to change after 06:17, move the save to a later run.
- **Keeping the sign-in for later.** An agent's live questions may want it one day; git has the code.

## Consequences
- **Credit:** wherever these numbers are shown, link to [RatBall](https://ratball.ca) and to [DARKO](https://darko.app).
- The file's numbers never go in this public repository. Tests use made-up rows under the real column names.
- A download is tried three times, seconds apart. If all fail, the phone hears, and that day's projections are lost unless someone saves the file by hand that day.
- Permission covers using the data. Selling anything with it in it was not asked about.
