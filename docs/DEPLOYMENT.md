# Deployment

Three pieces, each replaceable on its own:

```
 GitHub Actions (hourly)  ──writes──►  PostgreSQL (hosted)  ◄──reads──  Streamlit Community Cloud
 python -m ndwatch monitor                                              streamlit_app.py
```

The dashboard never contacts ndlegis.gov. If GitHub Actions or the Legislature's
site is down, the dashboard keeps serving stored data and shows a warning.

## Costs and limits (check current terms; free tiers change)

| Service | Plan | Expected cost | Limits that matter here |
|---|---|---|---|
| GitHub (public repo) | Free | $0 | Actions minutes are free for public repos. Scheduled runs can start several minutes late at busy times. GitHub turns off schedules after 60 days without repository activity; the workflows re-enable themselves daily. |
| PostgreSQL | Neon or Supabase free tier | $0 to start | About 0.5 GB storage. One assembly uses roughly 100–200 MB (mostly bill text and individual votes). Supabase pauses projects after a week without activity; hourly writes prevent that. If storage runs out, the paid tiers are about $19–25/month. |
| Streamlit Community Cloud | Free | $0 | Public apps only. The app sleeps after a period with no visitors; the next visitor wakes it (about 30 seconds). Around 1 GB memory. |

## Accounts and permissions you need

1. **GitHub**: you already own the repo. Nothing else.
2. **A PostgreSQL provider** (Neon recommended: <https://neon.tech>). Sign in with
   GitHub, create a project, copy the connection string. No payment details are
   needed for the free tier.
3. **Streamlit Community Cloud** (<https://share.streamlit.io>). Sign in with GitHub
   and allow it to read the repo.

## Step by step

### 1. Create the database
In Neon: *New project* → region *US East (Ohio)* or *US Central* → copy the
**connection string** (it starts with `postgresql://`). Tables are created
automatically on first use.

Optional, more secure: create a second, read-only role for the dashboard
(`GRANT SELECT ON ALL TABLES IN SCHEMA public TO dashboard_ro;`) and give that
URL to Streamlit. Note the Reviewer page needs write access; if you use a
read-only role, record review decisions with `python -m ndwatch review ...`
instead.

### 2. Give GitHub Actions the database URL
Repo → *Settings* → *Secrets and variables* → *Actions* → *New repository secret*:

- Name `DATABASE_URL`, value: the connection string.

Optional *Variables* (same page, *Variables* tab):

- `NDWATCH_EXTRA_ASSEMBLIES` = `69-2025` keeps the 2025 session loaded after the
  70th Assembly appears.

Then run it once by hand: *Actions* → *Monitor official sources* → *Run workflow*.
The first run loads the whole assembly (about 2–5 minutes). Bill text is
downloaded gradually, 1000 documents per run (about 25 minutes at a polite pace), so full-text detection is complete
after about 4 runs (the monitor keeps an hourly pace until this backlog is done).

### 3. Deploy the dashboard
share.streamlit.io → *Create app* → *Deploy a public app from GitHub* → repo
`MOREDataset/nd-lgbtq-legislative-watch`, branch `main`, file `streamlit_app.py`.
Under *Advanced settings* → *Secrets*, paste:

```toml
DATABASE_URL = "postgresql://...the same or a read-only connection string..."
NDWATCH_ADMIN_PASSWORD = "choose-a-long-password"   # enables the Reviewer page
```

Pick Python 3.12. Streamlit installs from `requirements.txt`.

### 4. Check it
- The top of every page shows when official sources were last checked.
- *About & Sources* lists each source with its last successful check.
- *Actions* → *Monitoring health check* runs every 6 hours and opens a GitHub
  issue (which emails you) if monitoring stops.

## Secrets
Secrets live only in GitHub Actions secrets and Streamlit secrets. `.env`,
`.streamlit/secrets.toml` and `data/` are git-ignored. Never paste a connection
string into an issue, commit, or chat.

## Moving off GitHub Actions later
The worker is one command: `python -m ndwatch monitor`. Any scheduler that can
run Python with `DATABASE_URL` set works (Render cron job, Fly.io machine,
a cloud function, a small VPS with cron). Nothing in the dashboard changes.

## If the hourly schedule never starts

GitHub sometimes delays or skips scheduled workflows, especially on new repos.
If **Actions → Monitor official sources** shows no runs labelled "schedule"
after a few hours, trigger it from a free outside scheduler instead:

1. GitHub → Settings → Developer settings → Fine-grained personal access tokens
   → **Generate new token**. Repository access: *only* this repository.
   Permissions: **Actions: Read and write** (nothing else). Pick an expiry and
   set a reminder to renew it.
2. Create a free account at <https://cron-job.org> → **Create cronjob**:
   - URL: `https://api.github.com/repos/MOREDataset/nd-lgbtq-legislative-watch/actions/workflows/monitor.yml/dispatches`
   - Schedule: every hour at minute 23
   - Advanced → Request method **POST**; headers
     `Authorization: Bearer <your token>`, `Accept: application/vnd.github+json`;
     body `{"ref":"main","inputs":{"force":"false"}}`
3. Save and use **Test run**: a new run should appear in the Actions tab.

The token lives only in cron-job.org, never in the repo. `force: false` lets the
program skip runs that are not due, so off-season runs end in seconds. You can
keep the GitHub schedule as well; the workflow's concurrency setting stops two
runs from overlapping.

## Polling policy
The workflow wakes hourly; the program decides whether a full check is due:

| Period (detected from official session data) | Full check every |
|---|---|
| Session active (a current session with actions in the last 21 days) | 60 min |
| Prefiling (a session starts within 90 days) | 120 min |
| Off season | 12 h |

North Dakota's calendar is also used as a floor, in case the official data
publishes a new session late: January to April of odd-numbered years count as a
session, and May of odd years and mid-November to December of even years count
as prefiling. Special sessions are caught by the "actions in the last 21 days" rule.

Change with `NDWATCH_POLL_*` variables. For 30-minute checks before hearings,
change the cron line to `"17,47 * * * *"` and set `NDWATCH_POLL_ACTIVE_MIN=30`.

## Before each new session (every other autumn)

The next regular session (70th Legislative Assembly) starts in January 2027;
prefiled bills and the organizational session come in December 2026.

What happens on its own (checked against the official files on 2026-12-16, which
already list `70-2027` with the 2027 Regular Session marked current, starting
2027-01-05, and an empty bills list):

- The monitor reads the official list of assemblies every run and starts watching
  the newest one (`70-2027`) with no settings change.
- The first bills that appear in that assembly are reported as real news ("new
  bill", "flagged as possibly affecting LGBTQ+ people"), not filed away quietly as
  history, because the monitor was already watching the assembly while it was empty.
- Once the current session has tracked bills, the Overview shows only that session
  (a switch brings back earlier sessions) and the Bills page starts on it.

What to check by hand:

1. **Keep the previous session updating.** Set the Actions variable
   `NDWATCH_EXTRA_ASSEMBLIES` to `69-2025`. Without it, the monitor switches to
   the new assembly as soon as it is published. The 2025 bills stay on the
   dashboard either way, but late changes to them (for example a referral) would
   not be picked up.
2. **Renew the cron-job.org token** if it expires before May. When it expires,
   only GitHub's own schedule is left, which has been running about every 6 hours,
   and the dashboard will show "Updates may be delayed" during the session.
3. **Check the database size.** The health check prints `database_size_mb` and
   opens a housekeeping issue when it gets close to the limit (see below).

## Housekeeping alerts (token renewal and Neon usage)

The health check (every 6 hours) opens a GitHub issue labeled **housekeeping**
when something needs your attention soon. It does not mark the check as failed,
and it opens one issue at a time: close the issue once it is handled.

- **cron-job.org token:** set the Actions *variable* `NDWATCH_BACKUP_TOKEN_EXPIRES`
  to the token's expiry date, e.g. `2027-05-31` (repository → Settings → Secrets
  and variables → Actions → Variables). You get an issue 14 days before. Even
  without the date, an issue opens if no run started by cron-job.org is seen for
  6 hours (usually an expired token). Turn that check off with the variable
  `NDWATCH_BACKUP_TRIGGER` = `off` if you stop using the backup.
- **Neon usage (optional but recommended):** add two Actions *secrets*:
  `NEON_API_KEY` (Neon Console → account or organization settings → API keys →
  create a key) and `NEON_PROJECT_ID` (Neon project → Settings → General →
  Project ID). The check then reads this month's network transfer and compute
  time from Neon and warns at 70% of the free plan's limit, or earlier if the
  month's pace would pass it. Database size is always checked.
- **Limits** default to Neon's free plan as of December 2026 (5 GB network
  transfer and 100 compute hours per month; size warning based on 512 MB). If
  your plan differs, set the variables `NDWATCH_NEON_TRANSFER_LIMIT_GB`,
  `NDWATCH_NEON_COMPUTE_LIMIT_HOURS`, `NDWATCH_STORAGE_LIMIT_MB`, or
  `NDWATCH_USAGE_WARN_PCT`.

## If the database fills up

Neon's free tier is about 0.5 GB. Most of the space is bill text (every version
of every bill) and individual votes. The monitor already deletes old bookkeeping
(source checks older than 60 days and skipped runs older than 14 days). If the
health check warns about size:

- Remove an old assembly you no longer need from `NDWATCH_EXTRA_ASSEMBLIES`; or
- move to Neon's paid tier (about $19/month); or
- ask for a cleanup that keeps only the matched passages of non-relevant bills'
  text (not built yet).

## If the database says "exceeded the quota"

Free database plans also limit how much **data is read out** and how many **hours
the database is awake** each month, not only how much is stored. If monitoring
runs fail with `Your account or project has exceeded the quota`, the database
provider has paused it until the monthly allowance resets (the dashboard then
shows a short "temporarily unavailable" notice instead of bills).

1. In the Neon console, open the project's **Usage** (or **Billing**) page to see
   which limit was reached and when it resets.
2. Nothing is lost: once it resets, the next hourly run catches up automatically.
3. In November 2026 this happened because every check re-read the full text of
   all ~3,800 bill versions (about 38 MB) up to three times. Since the November
   2026 fix, text is read only for bills that actually changed.
4. If it happens again, the options are a paid plan (about $19/month) or fewer
   checks outside the session (set `NDWATCH_POLL_PREFILING_MIN` / `NDWATCH_POLL_OFFSEASON_MIN`
   higher, and have cron-job.org call every 2 hours instead of every hour).

## Changing database tables

Tables are created automatically, but **existing tables are not changed**: if a
future code change adds a column, the hosted database needs that column added
by hand (or a migration tool). New tables are fine. The October 2026 review
changes add no tables or columns. The November 2026 fixes add none either (making
bill text load on demand does not change the table).
