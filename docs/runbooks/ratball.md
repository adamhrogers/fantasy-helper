# RatBall's projections

The daily run saves RatBall's and DARKO's projections for every team in your ESPN leagues (ADR 0060). Nothing in the app uses them yet.

## Connect it

Once, on your Mac, after the change is merged. From the repo folder:

```bash
git fetch origin main && git checkout --detach origin/main
```

```bash
scripts/fh-prod.sh league ratball
```

Your browser opens RatBall. Sign in and click **Allow**. The page says you can close it, and the Terminal says `✓ RatBall is connected`.

The next morning's run saves the first day, a minute or two after the reports. Its own notification, **RatBall save succeeded**, says `RatBall: 40 of 40 team projections saved.` (one for each team and source).

## When something's wrong

| You see | Do |
|---|---|
| "RatBall's sign-in has run out" | Run `scripts/fh-prod.sh league ratball` again |
| "team projections missing" for one morning | Nothing. The next run saves that day's |
| The same every morning, "changed its data format" | A code fix: RatBall changed its answers |
| The same every morning, "an unexpected response" | RatBall can't open a league: check that both are still saved on your RatBall Profile page |
| "port 8765 is in use" | Close the other Terminal that is still waiting, then try again |

## Stop it

```bash
scripts/fh-prod.sh league ratball --disconnect
```

Then remove Fantasy Helper on your RatBall Profile page. The files already saved stay in the private raw bucket, under `ratball/`, until someone deletes that folder in Cloudflare.
