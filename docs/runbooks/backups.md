# Backups

**Written:** 2026-11-23. **Design:** [ADR 0031](../decisions/0031-backups-in-a-locked-bucket.md). **Who:** Claude wrote the code and scripts. Adam does the Cloudflare steps (once), types the two new secrets, and runs the restore drill.

## Pausing and resuming

**The daily backup is on.** Adam paused it on 2026-11-29, while the app's design settled, and asked to turn it back on on 2026-12-25. Nothing was removed in between: the job kept getting each deploy's code, and only its Cloud Scheduler entry and its Healthchecks check were paused. There are no backups from between those dates, and the 2026-11-29 ones expire around 2027-01-03.

**To resume,** from an up to date copy of `main`:

1. Make a backup now. Expect `Backup succeeded` on the prod topic, with a table and row count:

```bash
gcloud run jobs execute backup --region us-east4 --wait
```

2. Turn the daily schedule back on, then check it. Expect `ENABLED`:

```bash
gcloud scheduler jobs resume backup --location us-east4
gcloud scheduler jobs describe backup --location us-east4 --format 'value(state)'
```

3. Look at the `backup` check in Healthchecks: it should be green. The run in step 1 reports to it, and a report un-pauses a check unless it is set to be resumed by hand. If it still says paused, press Resume.
4. Prove the new backup restores: `scripts/backup-drill.sh` (step 7 below). Near the top it names the backup it read and when that was taken (in UTC), which should be the one from step 1.

**To pause again,** stop the schedule, then pause the `backup` check on the Healthchecks site:

```bash
gcloud scheduler jobs pause backup --location us-east4
```

While it's paused:
- **New calls, locks, takes and logins have no copy outside Supabase**, and the free plan keeps no backups. Make one by hand before a risky migration (step 1 above).
- **Saved backups still expire** 35 days after they were made. After that there is nothing to restore.
- **If only the schedule is paused, the check goes down** at 10:17 Eastern the next morning. A run by hand also un-pauses the check, so pause it again afterwards.
- **After `scripts/gcp-setup.sh schedule` or `scripts/healthchecks-setup.sh`**, check that both are still paused. Both scripts include `backup`, and nobody has checked whether either one undoes a pause.

## What this is, in plain words

The database lives on Supabase's free plan, which keeps **no backups**. If that project were deleted, hit by a bad migration or locked out, the things that can't be remade would go with it: every call the app ever made (the season's evidence), the locks you tapped, your takes, and your league logins.

So, unless it's paused (above), every morning at 09:17 Eastern a `backup` job copies those tables into a **separate Cloudflare bucket** that nothing else can write to or delete from. Everything the pipeline *can* rebuild (rosters, projections, box scores) isn't copied: it comes back from the raw snapshots with `fh ingest`.

**The backup is not the thing stored in Supabase.** It's the copy outside Supabase. A backup nobody has ever restored is a hope, not a backup, so there is also a **restore drill** (below) that loads the newest copy into a throwaway database and checks every table.

## What is and isn't backed up

| Backed up (each night, in full) | Why |
|---|---|
| `users`, `leagues`, `platform_credentials`, `league_settings_versions` | Who you are, your leagues, their rules, and the logins. The logins are copied as the ciphertext they already are: **the backup never holds the encryption key**, so a stolen backup can't open them. The key stays in Bitwarden and Secret Manager |
| `recommendations`, `fact_sheets`, `reports`, `runs` | The registry and what was shown: the evidence |
| `brain_attempts` | What each try at writing a report with Claude cost, and the drafts that were accepted. It can't be remade without paying again |
| `team_forecasts` | Every team's projected total each morning. Old mornings can't be worked out again, and the chance to win learns from them |
| `game_locks`, `takes`, `chat_turns`, `push_subscriptions` | What you tapped, your opinions about players, your chats with Carter, and your phone's push address |
| `players`, `player_external_ids`, `nba_games` | Their ids are random, made when a player or game is first seen. Every call and lock refers to them by id, so a rebuilt table would orphan all of it |
| `projection_snapshots` | One row per projection pull, also with a random id. Every call names the pulls it used, and is graded against them. The projections themselves aren't copied: `fh ingest` reloads them under these ids |
| `standings` | Each Sleeper team's season points by week. Sleeper only sends today's totals |

Everything else (`teams`, `roster_entries`, `matchups`, `transactions`, `projection_rows`, `injury_observations`, `player_news`, `player_game_stats`, `raw_loads`, `league_player_values`) rebuilds from the raw store. A test fails if a table is on neither list.

## Do these, in this order

The rollout order for every code phase: infra before the merge, secrets before the merge, the merge deploys, then the schedule and Healthchecks.

### A. Before the merge

1. **Cloudflare, one thing at a time** (about ten minutes). Claude will walk you through each; tell it what you see if the wording differs.
   1. **Create the bucket** `fantasy-helper-backups` (R2 → Create bucket, location automatic).
   2. **Lock it:** the bucket's Settings → **Bucket lock rules** → add a rule that applies to the whole bucket and keeps every object for **30 days**. Nobody can delete or overwrite a backup for 30 days, whatever key is used, including yours.
   3. **Expire old backups:** Settings → **Object lifecycle rules** → add a rule that deletes objects **35 days** after they were created (five days after the lock lets go).
   4. **A token of its own:** R2 → Manage API tokens → Create API token, **Object Read & Write**, scoped to **only** `fantasy-helper-backups`, named `backup-job`. Save its **access key ID** and **secret access key** in Bitwarden. It is not the raw bucket's token, so the jobs that read the public internet can never reach a backup.
2. **Create the cloud side**, from the PR's branch (it only adds): the `fh-backup` account, its two secrets, and the job's placeholder:

```bash
scripts/gcp-setup.sh infra
```

3. **Type the two new secrets** at the hidden prompts (values from Bitwarden; nothing is shown or saved on the laptop):

```bash
scripts/gcp-secrets.sh fh-backup-r2-access-key-id fh-backup-r2-secret-access-key
```

### B. Merge

4. **Merge the PR.** The deploy builds the image, migrates (this PR adds no migration; the lock button's migration 0009 runs when that PR merges, which should be first) and deploys the `backup` job on its own account. No backup runs yet: nothing schedules it.

### C. After the merge

5. **Schedule it** (Cloud Scheduler, 09:17 Eastern) and **set its Healthchecks check** (the script asks for the Healthchecks API key at a hidden prompt):

```bash
scripts/gcp-setup.sh schedule
scripts/healthchecks-setup.sh
```

6. **Run it once by hand** and look: the prod topic should say `Backup succeeded`, with a table and row count.

```bash
gcloud run jobs execute backup --region us-east4 --wait
```

7. **Run the restore drill** (needs Homebrew's `postgresql@17`; about two minutes; it never touches prod):

```bash
scripts/backup-drill.sh
```

   Expect `✓ every file is there and matches its checksum`, a row count per table, then `Drill passed`. Any `✗` line: stop and tell Claude.

8. **Lock the raw bucket's public prefixes** (Cloudflare, once; see the next section). This is separate from the backup bucket and protects the history from a leaked key.

## Raw bucket: lock the public prefixes

The raw bucket keeps every snapshot, forever (rule 8: a missed day can't be recovered). A leaked key could delete them. A **bucket lock rule per prefix, with no end date** stops that for the public datasets. In the raw bucket's Settings → Bucket lock rules, add one rule for each of these prefixes (**one rule per dataset, not one on `espn/`**):

```
espn/season/
espn/players_projections/
espn/game_logs/
espn/pro_schedule/
espn/athletes/
espn/injuries/
sleeper/state/
sleeper/players/
sleeper/projections_season/
sleeper/projections_week/
fh/snapshot_complete/
```

**Don't lock `ratball/`.** Its owner lets us use the data and may ask for it back (ADR 0062).

**Never lock `espn/leagues/` or `sleeper/leagues/`.** Those hold a league's own data (and a friend's, later), and a friend who leaves must be deletable (ADR 0023). A rule on all of `espn/` would cover them, which is why each dataset has its own. A test checks this list against `pipeline/snapshot.py`, so a new dataset can't be forgotten.

## The exit test (M3's "done when"), same day

**Passed 2026-11-29.** Results, including which parts were done earlier: [m3-plan.md](../m3-plan.md), "How M3 finished".

1. **Laptop closed.** The night before, shut the laptop. In the morning: the notification, both tabs current, and five green checks in Healthchecks (the four from before, plus `backup` after 09:17). While backups are paused, expect four green checks and a paused `backup`.
2. **A deliberately broken run.** It breaks nothing real: it points one `weekly` run at an empty raw store, so its freshness gate finds no marker, retries twice and fails before touching the database. **Claude does not run this until you say go.**

```bash
gcloud run jobs execute weekly --region us-east4 --update-env-vars=FH_RAW_STORE=local --wait
```

   Expect, over about 8 minutes: two "retrying" notes, a loud `Weekly run failed` on the prod topic ("this morning's snapshot isn't saved yet, after 3 attempts"), a failed execution, a failed row in the run log, and Healthchecks' `weekly` check down. Then start `weekly` by hand (`gcloud run jobs execute weekly --region us-east4 --wait`) and watch the check come back up.
3. **A backup restores:** `scripts/backup-drill.sh` prints matching counts (step 7 above).

## Checking on it

- **Every morning** (when not paused): nothing to do. A failed or missing backup is an urgent alert on the prod topic, and Healthchecks' `backup` check goes down if no run reports by 10:17.
- **A backup's contents:** `uv run fh backup verify` reads the newest back and checks every file against its manifest (needs the backup token in the environment; the drill script does this for you).
- **Size:** each backup is a full copy, a few MB now. R2's free tier is 10 GB and 35 days are kept, so it's fine for a long time. If one grows past about 100 MB, change to storing only what's new (ADR 0031's first lever).

## If the database is lost (a real restore)

1. Make a new, empty Supabase project (same region), and put its URLs in Secret Manager (`scripts/gcp-secrets.sh fh-database-url fh-api-database-url fh-supabase-url`).
2. Bring it to the backup's schema, load the newest backup, then move to the latest schema. The restore refuses a database that isn't empty, or whose name isn't plainly a scratch one unless you type its name:

```bash
DATABASE_URL=<the new project's session pooler URL> uv run fh backup restore --migrate --confirm-database postgres
DATABASE_URL=<the same> uv run fh migrate
```

3. Rebuild everything else from the raw store: start the `daily` job's `ingest` (`gcloud run jobs execute daily --region us-east4 --args=ingest --wait`, as in [prod-database.md](prod-database.md) step 6a).
4. Check: `scripts/fh-prod.sh doctor`, then open both reports.

The encryption key is **not** in the backup. Without it the saved league logins can't be opened; keep it in Bitwarden (it is the same key as `fh-encryption-key`).

## Why not `pg_dump`, or Supabase's paid backups

`pg_dump` needs a program in the image that matches Supabase's Postgres version, and every dump carries Supabase's own roles and extensions. Supabase's backups are $25 a month. This is about a hundred lines of Python we can test, in files any tool can read.
