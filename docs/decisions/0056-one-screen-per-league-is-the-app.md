# ADR 0056: One screen per league is the app

**Status:** Accepted · 2026-12-25 · builds on ADR 0026 (saved reports), 0029 (the API), 0030 (push), 0037 (lock-in v2) and 0054 (the saved screen); step 5, the last, of the approved redesign

## Context

The app had two tabs, Today and This Week, each a list of cards per league. The redesign put one screen per league beside them, behind a "Try the new look" link, while it was built. Adam asked for it to become the default on 2026-12-24.

## Decision

- **The league screens are the whole app.** The two tabs, their addresses, the link and the weekly chart's old drawing are removed. Every address opens the same app, so an old Home Screen icon or an old notification still works.
- **A league with no screen shows its report as cards:** a report saved before screens existed, or a morning when the screen couldn't be built. The cards stay in the saved report for this, and More shows the ones the screen has no place for.
- **The weekly report is still built and saved every morning, but not shown or announced.** Claude's tools read the weekly sheet and the rival values its run makes. `GET /v1/reports/weekly` stays, and `fh report open weekly` still shows it.
- **One notification a day, with one address (`/today`).** The Monday one is gone (it changes ADR 0030). `delivery/push.py` refuses to write a message for a weekly report, and the service worker opens only that address.
- **Only the daily job gets the private push key.** The weekly job sends nothing, so it isn't handed the key. Both jobs run as `fh-reports`, which can still read the secret.
- **The side by side card is gone from both reports** (it changes ADR 0037, stage 2). Its facts stay on the weekly sheet, because Claude's tools use them. `CardKind.HEAD_TO_HEAD` stays, because saved reports hold such cards; the app hides them.

## Why

Two tabs repeated each other, and Adam asked for less to read. Keeping both looks would mean two sets of screens to test for every change. The weekly run costs a few minutes of compute a day and other parts need its numbers, so stopping it would break more than it saves.

## Rejected

- **Keeping the old tabs behind a link.** Nobody asked for them, and code that isn't used stops being right without anyone noticing. Reverting this pull request brings them back.
- **Stopping the weekly job.** Claude's tools would lose the week's facts and the rival values.
- **Sending old addresses to an error page.** A notification sent before the update may still be on the phone.
- **Removing `HEAD_TO_HEAD` from the card kinds.** Every saved lock-in report since 2026-11-29 would fail to load.

## Consequences

- A phone that hasn't taken the update keeps the old tabs until "Update" is tapped. They still work: the API didn't change.
- If the daily run can't work out a points league's moves and the weekly run then can, those moves are logged and graded but not shown. The app says the moves couldn't be worked out, and the daily run's own notification warns. Showing them would mean the weekly run editing the daily report.
- The numbers only the weekly cards worded (each player's games this week, for one) are on the screen or under More, not as sentences.
