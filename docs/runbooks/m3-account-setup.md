# M3 setup: accounts and secrets Adam creates while M2 runs

**Written:** 2026-11-06. **Who:** Adam, by hand. **Time:** about an hour in total. **Cost:** $0 (every service stays inside its free tier; Google Cloud and Cloudflare R2 may ask for a card on file).

This prepares everything M3 needs, so that M3 can start building as soon as M2's first pieces land. It doesn't build or deploy anything.

## Progress

**Checked 2026-11-07 by Claude** (section 5 on 2026-11-14), against `gh secret list` (names and dates only), the names in the laptop's `.env`, and live checks. No value was read. What now exists, dev and prod side by side: [accounts-and-secrets.md](accounts-and-secrets.md).

| Section | Status |
|---|---|
| 1. GitHub `prod` environment | **Done.** `prod` exists and only `main` can use it; `LANGSMITH_API_KEY` is set there |
| 2. Supabase prod | **Done** (Adam, 2026-11-07). `DATABASE_URL` is in `prod`. Claude hasn't checked the region, plan or sign-up setting; part 2 checks them when it migrates prod |
| 3. Encryption key and alerts | **Done.** `FH_ENCRYPTION_KEY` and `FH_NTFY_TOPIC` are in `prod`. The phone gets the cloud runs' notifications on its prod subscription (Adam, 2026-11-14) |
| 4. Cloudflare R2 | **Done.** Bucket, token, and the three values in `prod` and the laptop's `.env`. `fh doctor --only raw` passed against the live bucket |
| 5. Google Cloud | **Done** (2026-11-14). Project `fantasy-helper` (its ID is in Bitwarden and `gcloud config get project`), billing linked, a $5 budget, `gcloud` 593 from Google's installer, region `us-east4`, the four services on. Checked by Claude with `gcloud` |
| 6. Healthchecks.io | **Account done** (Adam, 2026-11-14). `FH_HEALTHCHECKS_PING_KEY` is in `prod` and in Secret Manager. The pings have been live since 2026-11-14 (ADR 0025), and the checks' schedules are set by `scripts/healthchecks-setup.sh` ([prod-database.md](prod-database.md), step 9), never typed into the website |
| 7. iPhone | **Done.** iOS 16.4 or later (Adam, 2026-11-14), so Web Push works from the Home Screen app in part 4 |

**All eight `prod` secrets are set** (the last, `FH_HEALTHCHECKS_PING_KEY`, on 2026-11-14). **Every account M3 needs exists.** Your password manager is **Bitwarden** (2026-11-07).

*Earlier check, 2026-11-06, at the start of M3:* the repository secret `LANGSMITH_API_KEY` was set and CI's LangSmith smoke trace passed on `main`; nothing else was done. Two fixes since the first version: the gcloud install command (section 5), and a new section 6 for the missed-run watchdog that docs/runbooks/run-events.md plans for M3.

## Before each step

**Two rules for every step:**
- **Secrets never go into the chat.** As soon as a value appears, save it in Bitwarden. Where a step ends in `gh secret set`, run it in your own Terminal app and paste the value at its hidden prompt.
- **Names, regions and project IDs aren't secret.** Tell me those when you're done.

All production secrets go into a GitHub **environment** called `prod`, not into plain repository secrets. Only the deploy and scheduled jobs get access to it, so CI runs on pull requests can't touch production.

---

## 1. GitHub: the `prod` environment (5 min)

- [x] On GitHub, open the repo and go to **Settings → Environments → New environment**. Name it `prod`.
- [x] Under **Deployment branches and tags**, choose **Selected branches and tags** and add `main`.
- [x] Finish the open item from M1: set the LangSmith key as a *repository* secret so CI can send its smoke trace. **Done** (set 2026-11-06; the smoke trace passes on `main`). For reference, the command was:

```bash
gh secret set LANGSMITH_API_KEY
```

- [x] Add the same key to `prod`, because production jobs trace too:

```bash
gh secret set LANGSMITH_API_KEY --env prod
```

## 2. Supabase: the production project (10 min)

- [x] Open [supabase.com/dashboard](https://supabase.com/dashboard). Go to **Organization settings → Billing** and check that it says **Free plan**. This confirms the limits in ADR 0021: a 500 MB database, 2 active projects, no automatic backups.
- [x] Create a **New project** in the same organization as dev:
  - **Name:** `fantasy-helper-prod`
  - **Region:** **East US (North Virginia)**, which is `us-east-1`, the same region as dev (ADR 0020)
  - **Database password:** click Generate, then save it in your password manager right away. Supabase won't show it again.
- [x] Don't create a third project. The free plan allows two active projects, and dev plus prod uses both.
- [x] When the project is ready, click **Connect** and copy two connection strings into your password manager, each with your password filled in:
  - **Session pooler** (port 5432): this is the prod `DATABASE_URL`
  - **Transaction pooler** (port 6543): the API may use this one
- [x] Put the session pooler URL into the `prod` environment:

```bash
gh secret set DATABASE_URL --env prod
```

- [x] Save the **Project URL** and the **publishable (anon) key** from **Project Settings → API** in your password manager. They aren't secret (the phone app ships them), but they stay out of the public repo. M3 puts them where they're needed. *(2026-11-15: the key the app needs is the **publishable** one, `sb_publishable_...`. Supabase is retiring the older `anon` key at the end of 2026, so if you saved that one, copy the publishable key before part 4.)*
- [x] Go to **Authentication → Sign In / Providers**. Keep **Email** on, and turn **off** "Allow new users to sign up". The app is invite-only.
- [x] Leave Site URL, redirect URLs and email templates alone. M3 sets them once the app has an address.

**Good to know:** Supabase's built-in email only delivers to members of your Supabase organization, and at most 2 emails an hour. That's fine for you as user one, as long as you sign in to the app with **the same email your Supabase account uses**. Friends (M7) will need a custom email sender, which needs a domain you own (see section 6).

## 3. Encryption key and alerts for production (5 min)

Production gets its **own** encryption key, different from dev (ADR 0007). Losing it isn't a disaster: you would re-enter your ESPN cookies. Keep it in your password manager anyway.

- [x] In your own Terminal app (not the Claude app), from the project folder, generate the key and copy it into your password manager:

```bash
uv run fh keygen
```

- [x] Paste it into the `prod` environment:

```bash
gh secret set FH_ENCRYPTION_KEY --env prod
```

- [x] Give production its **own** ntfy topic, separate from the laptop's (decided 2026-11-07). You can tell at a glance which machine is talking, mute one without the other, and a leaked dev topic doesn't expose prod. Generate one in your own Terminal app and copy it into your password manager:

```bash
uv run fh keygen --topic
```

- [x] Put it into the `prod` environment:

```bash
gh secret set FH_NTFY_TOPIC --env prod
```

- [x] In the ntfy app on your iPhone, tap **+**, subscribe to the new topic, and name it "Fantasy Helper prod". Keep the old subscription: the laptop still uses it. *(The first cloud run, 2026-11-07 at 17:17 Eastern, proves this: its success notification arrives on this subscription.)*

## 4. Cloudflare: R2 for the raw archive and backups (10 min)

R2 holds every raw snapshot forever, the end-of-season archives and the nightly database backups (ADR 0021). The free tier gives 10 GB of storage, 1 million writes and 10 million reads a month, and downloads are free. We expect to use about 0.3 GB a season.

- [x] Sign up at [dash.cloudflare.com](https://dash.cloudflare.com) on the Free plan, and turn on two-factor authentication.
- [x] Open **R2 Object Storage** and finish the R2 checkout. It's free; Cloudflare may ask for a card on file.
- [x] **Create bucket:**
  - **Name:** `fantasy-helper-raw`
  - **Location:** Automatic, with the hint **Eastern North America (ENAM)**
  - **Default storage class:** **Standard**. Infrequent Access isn't covered by the free tier.
  - **Public access:** leave it off
- [x] Go to **R2 → Manage API tokens → Create API token**:
  - **Permissions:** **Object Read & Write**
  - **Scope:** **Apply to specific buckets only**, then pick `fantasy-helper-raw`
  - **TTL:** forever
- [x] Copy the **Access Key ID**, the **Secret Access Key** (shown only once) and the S3 endpoint (`https://<account id>.r2.cloudflarestorage.com`) into your password manager. Then run these three commands one at a time, pasting each value:

```bash
gh secret set FH_R2_ACCESS_KEY_ID --env prod
```

```bash
gh secret set FH_R2_SECRET_ACCESS_KEY --env prod
```

```bash
gh secret set FH_R2_ENDPOINT --env prod
```

- [x] The three R2 values are in the laptop's `.env` too (2026-11-07), for the one-time upload of the snapshot backlog.
- **Later, in part 4:** the phone app's home on Cloudflare Workers (static assets; decided 2026-11-16, because Cloudflare now says to start new projects there; Pages is what ADR 0009 first named). Either way you connect the repository once and authorize Cloudflare's GitHub app ([the archived plan](../archive/m3-plan-phases-0-4.md), Phase 3).

## 5. Google Cloud: Cloud Run for the API (15–20 min)

The Cloud Run free tier covers 2 million requests, 180,000 vCPU-seconds and 360,000 GiB-seconds a month. `us-east4` (Northern Virginia) is a Tier 1 pricing region, next to the database.

**Done 2026-11-14.** The steps as they were actually done, for a rebuild:

- [x] At [console.cloud.google.com](https://console.cloud.google.com), create a project called `fantasy-helper`. **Write down the project ID**; it differs from the name. It isn't secret, but it stays out of this public repo: it's in Bitwarden.
- [x] Go to **Billing** and link the **open** billing account ("My Billing Account 1"; an older, closed one also shows up). Cloud Run requires billing, even inside the free tier.
- [x] Go to **Billing → Budgets & alerts → Create budget**: **$5 a month**, email alerts at 50%, 90% and 100%. Ours covers the whole billing account, which includes this project. A budget only warns you; it doesn't stop spending. M3 also caps the service at one or two instances.
- [x] Install the Google Cloud command-line tool with **Google's own installer, not Homebrew**. This Mac is Intel, and Homebrew no longer builds packages for Intel Macs, so `brew install` and `brew upgrade` compile from source, for hours (see "This Mac and Homebrew" in docs/reference/engineering-notes.md). Google's download is ready-made, and it uses the Python 3.12 already installed:

```bash
cd ~ && curl -O https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/google-cloud-cli-darwin-x86_64.tar.gz
```

```bash
tar -xf google-cloud-cli-darwin-x86_64.tar.gz && rm google-cloud-cli-darwin-x86_64.tar.gz
```

```bash
./google-cloud-sdk/install.sh
```

  Answer **no** to installing Python 3.14 (3.12 works; gcloud supports 3.10 to 3.15) and **yes** to updating your PATH. Open a new terminal tab afterwards. Updates: `gcloud components update`.

- [x] Sign in. This opens your browser:

```bash
gcloud auth login
```

- [x] Claude did the rest with `gcloud`: point it at the project, set the region, and turn on the four services M3 uses (Cloud Run, Artifact Registry for images, Secret Manager, and keyless deploys from GitHub), plus the Budget API so the budget can be checked from the command line:

```bash
gcloud config set project YOUR_PROJECT_ID
```

```bash
gcloud config set run/region us-east4
```

```bash
gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com iamcredentials.googleapis.com billingbudgets.googleapis.com
```

GitHub Actions will deploy without a key file, using Workload Identity Federation. M3 gives you the exact commands to run for that.

## 6. Healthchecks.io: the missed-run watchdog (5 min)

A run that never starts can't report itself: the GitHub scheduler skipped it, or scheduled workflows were turned off. Healthchecks.io expects a ping from each scheduled run and alerts you when one doesn't arrive on time. The same check covers the 7:45 a.m. late-report alert (docs/runbooks/run-events.md). It runs outside both GitHub and Google Cloud, so it still works when they don't. The free Hobbyist plan has 20 checks; M3 uses about five.

- [x] Sign up at [healthchecks.io](https://healthchecks.io) on the free plan, and turn on two-factor authentication.
- [x] Open your project and go to **Integrations → ntfy → Add integration**:
  - **Server URL:** `https://ntfy.sh`
  - **Topic:** the prod topic from section 3
  - **Priority for "down" events:** High
- [x] Remove the **email** integration that's on by default, unless you also want these alerts by email.
- [x] Go to **Settings** (the project's, not your account's) → **Ping key** → **Create**. Copy it into your password manager, then run:

```bash
gh secret set FH_HEALTHCHECKS_PING_KEY --env prod
```

- [x] Don't create any checks. The scheduled jobs create them on their first ping. (Their schedules were first typed into the website, which saved them in UTC and raised a false alert; since 2026-11-15 `scripts/healthchecks-setup.sh` sets them.)

## 7. Your phone, and the later items (2 min)

- [x] Check that your iPhone runs **iOS 16.4 or later** (Settings → General → About). Web Push needs it, and the app has to be added to the Home Screen; we'll do that together in M3.
- [ ] **Later, not now:**
  - **Before M4:** the Claude API key goes into **Google Secret Manager** (the report jobs read their secrets there since 2026-11-14, not from GitHub), with a monthly spend limit set in the Anthropic Console. The LangSmith key goes there too. The steps are in [ai-reports.md](ai-reports.md).
  - **Before M7:** friend invites need a custom email sender (for example Resend's free tier). That requires a domain you own, about $10–15 a year. Decide whether you want one before the beta.
  - **Before M8:** an API key from the second model provider, for the Skeptic.

---

## When you're done, tell me

- "Prod Supabase created in us-east-1, sign-ups off"
- "R2 bucket and token done"
- "GCP project ID: …, billing and the $5 budget on, gcloud signed in"
- "Healthchecks ntfy integration and ping key done"

I'll check with `gh secret list --env prod`, which shows names only, never values. The list should have these 8 names (7 set on 2026-11-07; the Healthchecks key waits for section 6):

| Secret (`prod` environment) | From |
|---|---|
| `DATABASE_URL` | Supabase prod, session pooler |
| `FH_ENCRYPTION_KEY` | `uv run fh keygen` (new, prod only) |
| `FH_NTFY_TOPIC` | `uv run fh keygen --topic` (new, prod only) |
| `LANGSMITH_API_KEY` | LangSmith (also set as a repository secret, for CI) |
| `FH_R2_ACCESS_KEY_ID` | Cloudflare R2 API token |
| `FH_R2_SECRET_ACCESS_KEY` | Cloudflare R2 API token |
| `FH_R2_ENDPOINT` | Cloudflare R2 API token |
| `FH_HEALTHCHECKS_PING_KEY` | Healthchecks.io project settings |

**I add these myself in M3:** the Web Push (VAPID) keys, generated straight into secrets, and the Cloud Run deploy identity.
