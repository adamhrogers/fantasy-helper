# Security

What is protected, and the rules that protect it. Read this before you touch sign-in, the API, secrets, permissions, logs, or anything that handles league data. What a reviewer looks for in each change is in [REVIEW.md](REVIEW.md).

## Reporting a problem

Please don't put the details in a public issue. Use **Report a vulnerability** on this repository's Security tab. If that button isn't there, open an issue that says only that you've found a problem, and leave the details out.

## What we protect, and from whom

- **League logins.** ESPN cookies open someone's whole account, so they matter most.
- **People's data:** emails, leagues, rosters, opinions, and leaguemates who never signed up for this.
- **The record:** saved calls and daily snapshots, which can't be recreated.
- **Money:** paid model calls and cloud use.

Assume an attacker has read this public repo and knows the API's address. Outsiders getting in matters as much as one user seeing another's data.

## Principles

1. **Secrets never reach git, chat, a log, a trace or a model.** Keys are generated straight into where they live. Passwords and cookies are typed at a hidden prompt.
2. **Each part gets only the access it needs.** The jobs that fetch public data, the jobs that build reports, the backup and the API each run under a separate account with a short list of secrets, and tests check those lists. The internet-facing API never holds the key that decrypts league logins (ADRs 0027, 0029).
3. **League logins are encrypted** in the database, and the key is kept somewhere else (ADR 0007).
4. **Every API route needs a valid sign-in,** except the `/livez` health check. The API checks each token itself and never creates a user (ADR 0029).
5. **Every query is limited to the signed-in user.** Every table has row-level security with no public access, and a test fails if one doesn't (ADR 0007).
6. **Text from outside is data, never instructions.** That includes news, team names and player notes given to a model. Models get read-only tools (ADR 0003).
7. **The server sends requests only to known hosts,** never to an address a user supplied without checking it against a fixed list (ADR 0030).
8. **Notifications and ops alerts pass through other companies,** so they carry no names, league data or secrets (ADRs 0011, 0030).
9. **The phone keeps one copy of the last report** so the app opens at once. Signing out deletes it, and only the page stores it, never the service worker (ADR 0059).
10. **Spending has a hard limit** on each run, checked before every model call (ADR 0040).

## This repository is public

- Never commit a league's name or ID, a leaguemate, an email address, a project or topic ID, or which real players are on a user's roster or in their opinions. Those live in the database or `.env`. Use made-up leagues and rosters in docs, tests and screenshots, and record the general idea instead of the real case.
- Recorded API responses come only from the redacting recorder, never edited by hand (ADR 0012).
- A script that checks or records real league data prints structure and counts, never leaguemates' names. Commands meant to show users their own leagues, such as `fh league list`, are fine, but their output stays out of git, pull requests and CI.
- gitleaks scans every commit and the full history. It finds keys, not names, so names are on us.

## Working with production

- **Only Adam runs a command that reads a production secret,** `scripts/fh-prod.sh` above all. Claude gives Adam the command to run. The one exception is the read-only login below, and only when Adam says yes.
- Checking the cloud's state without reading a secret's value is fine: jobs, schedules, run history and job logs.
- To look at production data, use the login that can only read, through `scripts/fh-sql.sh` ([docs/runbooks/read-only-access.md](docs/runbooks/read-only-access.md)). It can't see league logins or change anything.
- A GitHub Action is pinned to a full commit, and code from an unreviewed branch never runs where production secrets are available.

## Before friends join

[The friends beta (M7)](docs/roadmap.md#m7--friends-beta--from-about-dec-8) can't start until a penetration test has run and every serious finding is fixed, a test proves one user can't read another's data, and there is a decision on saving friends' ESPN logins without giving the API the decryption key.
