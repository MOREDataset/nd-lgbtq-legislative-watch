"""Housekeeping warnings for the people running the site (not shown to visitors).

Checked by `python -m ndwatch health` every 6 hours. Each warning becomes a GitHub
issue, so the repository owner gets a notification before something breaks:

1. The cron-job.org backup trigger: its GitHub token expires on a date the owner
   picked. We warn 14 days ahead when that date is set (NDWATCH_BACKUP_TOKEN_EXPIRES),
   and in any case when no run started by the backup trigger was seen for 6 hours.
2. Neon free-plan usage: monthly network transfer and compute, read from Neon's API
   when NEON_API_KEY and NEON_PROJECT_ID are set; database size is always checked.
   We warn at 70% of a limit, or when the month's pace would exceed it.

Every limit can be changed with an environment variable, because free plans change.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, date, datetime

import httpx

TOKEN_WARN_DAYS = 14
BACKUP_SILENT_HOURS = 6
NEON_API = "https://console.neon.tech/api/v2"


@dataclass
class Warning_:
    key: str  # short id, used in the issue title
    title: str
    detail: str


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v.strip() if v and v.strip() else default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _parse_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


# ------------------------------------------------------------------ backup trigger token


def token_warning(expires: date | None, today: date) -> Warning_ | None:
    if expires is None:
        return None
    left = (expires - today).days
    if left < 0:
        return Warning_("token", "The cron-job.org GitHub token has expired",
                        f"The token used by the hourly backup trigger expired on {expires:%B %d, %Y}. Until it is "
                        "renewed, updates depend only on GitHub's own schedule, which can be several hours apart. "
                        + RENEW_STEPS)
    if left <= TOKEN_WARN_DAYS:
        return Warning_("token", f"Renew the cron-job.org GitHub token (expires in {left} day{'s' if left != 1 else ''})",
                        f"The token used by the hourly backup trigger expires on {expires:%B %d, %Y}. " + RENEW_STEPS)
    return None


RENEW_STEPS = (
    "To renew: GitHub → Settings → Developer settings → Fine-grained personal access tokens → open the token → "
    "Regenerate (pick a new expiry date). Paste the new token into the cron-job.org job's Authorization header "
    "(`Bearer <token>`). Then update the Actions variable NDWATCH_BACKUP_TOKEN_EXPIRES to the new date "
    "(GitHub repository → Settings → Secrets and variables → Actions → Variables). Steps: docs/DEPLOYMENT.md."
)


def backup_trigger_warning(last_dispatch: datetime | None, now: datetime) -> Warning_ | None:
    """`last_dispatch` = when the newest monitor run started by the backup trigger was created (UTC)."""
    if last_dispatch is None:
        return Warning_("backup", "The hourly backup trigger has not started any monitoring run",
                        "No monitoring run started by cron-job.org was found. If the backup is set up, its GitHub "
                        "token may have expired or been revoked. " + RENEW_STEPS)
    hours = (now - last_dispatch).total_seconds() / 3600
    if hours > BACKUP_SILENT_HOURS:
        return Warning_("backup", f"The hourly backup trigger has been silent for {hours:.0f} hours",
                        f"The last monitoring run started by cron-job.org was on {last_dispatch:%B %d, %Y at %H:%M} UTC. "
                        "The most common cause is an expired GitHub token. Also check the job's history on "
                        "cron-job.org. " + RENEW_STEPS)
    return None


def last_backup_dispatch(repo: str, token: str, client: httpx.Client | None = None) -> datetime | None:
    url = f"https://api.github.com/repos/{repo}/actions/workflows/monitor.yml/runs"
    c = client or httpx.Client(timeout=30)
    r = c.get(url, params={"event": "workflow_dispatch", "per_page": 1},
              headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    r.raise_for_status()
    runs = r.json().get("workflow_runs") or []
    if not runs:
        return None
    return datetime.fromisoformat(runs[0]["created_at"].replace("Z", "+00:00")).astimezone(UTC).replace(tzinfo=None)


# ------------------------------------------------------------------ Neon usage


@dataclass
class NeonUsage:
    transfer_bytes: int | None
    compute_seconds: int | None
    period_start: datetime | None
    period_end: datetime | None


def fetch_neon_usage(api_key: str, project_id: str, client: httpx.Client | None = None) -> NeonUsage:
    c = client or httpx.Client(timeout=30)
    r = c.get(f"{NEON_API}/projects/{project_id}",
              headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"})
    r.raise_for_status()
    p = r.json().get("project") or {}

    def ts(v):
        return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(UTC).replace(tzinfo=None) if v else None

    return NeonUsage(transfer_bytes=p.get("data_transfer_bytes"), compute_seconds=p.get("compute_time_seconds"),
                     period_start=ts(p.get("consumption_period_start")), period_end=ts(p.get("consumption_period_end")))


def _limit_warning(key: str, what: str, used: float, limit: float, unit: str, fraction_of_month: float | None,
                   warn_pct: float, advice: str) -> Warning_ | None:
    if limit <= 0:
        return None
    pct = 100 * used / limit
    pace = 100 * used / limit / fraction_of_month if fraction_of_month and fraction_of_month >= 0.2 else None
    if pct < warn_pct and (pace is None or pace < 100):
        return None
    head = f"Neon {what} is at {pct:.0f}% of the free plan's monthly limit"
    if pct < warn_pct and pace is not None:
        head = f"Neon {what} is on pace to pass the free plan's monthly limit"
    detail = (f"Used so far this month: {used:.2f} {unit} of {limit:g} {unit} ({pct:.0f}%)."
              + (f" At this pace the month would end near {pace:.0f}%." if pace is not None else "")
              + " If a limit is passed, Neon pauses the database until the month resets and the site shows "
                "'temporarily unavailable'. " + advice)
    return Warning_(key, head, detail)


def neon_warnings(u: NeonUsage, now: datetime) -> list[Warning_]:
    warn = _float("NDWATCH_USAGE_WARN_PCT", 70)
    frac = None
    if u.period_start and u.period_end and u.period_end > u.period_start:
        frac = max(0.0, min(1.0, (now - u.period_start) / (u.period_end - u.period_start)))
    out = []
    if u.transfer_bytes is not None:
        w = _limit_warning("transfer", "network transfer", u.transfer_bytes / 1e9,
                           _float("NDWATCH_NEON_TRANSFER_LIMIT_GB", 5), "GB", frac, warn,
                           "Most transfer comes from the website reading data; see 'If the database says "
                           "\"exceeded the quota\"' in docs/DEPLOYMENT.md.")
        if w:
            out.append(w)
    if u.compute_seconds is not None:
        w = _limit_warning("compute", "compute time", u.compute_seconds / 3600,
                           _float("NDWATCH_NEON_COMPUTE_LIMIT_HOURS", 100), "hours", frac, warn,
                           "Compute is used while the database is awake (monitoring runs and site visits).")
        if w:
            out.append(w)
    return out


def storage_warning(size_mb: float | None) -> Warning_ | None:
    if size_mb is None:
        return None
    limit = _float("NDWATCH_STORAGE_LIMIT_MB", 512)
    if size_mb < limit * _float("NDWATCH_USAGE_WARN_PCT", 70) / 100:
        return None
    return Warning_("storage", f"The database is {size_mb:.0f} MB, close to its {limit:g} MB limit",
                    "See 'If the database fills up' in docs/DEPLOYMENT.md.")


# ------------------------------------------------------------------ all together


def housekeeping_warnings(size_mb: float | None, now: datetime | None = None,
                          client: httpx.Client | None = None) -> tuple[list[Warning_], list[str]]:
    """(warnings, notes). Notes say which checks were skipped and why; they never fail anything."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    warnings: list[Warning_] = []
    notes: list[str] = []

    w = storage_warning(size_mb)
    if w:
        warnings.append(w)

    expires = _parse_date(_env("NDWATCH_BACKUP_TOKEN_EXPIRES"))
    if _env("NDWATCH_BACKUP_TOKEN_EXPIRES") and expires is None:
        notes.append("NDWATCH_BACKUP_TOKEN_EXPIRES is not a date like 2027-05-31; token reminder skipped.")
    w = token_warning(expires, now.date())
    if w:
        warnings.append(w)
    elif expires is None:
        notes.append("Token expiry date not set (Actions variable NDWATCH_BACKUP_TOKEN_EXPIRES); "
                     "relying on the silent-trigger check.")

    repo, gh = _env("GITHUB_REPOSITORY"), _env("GITHUB_TOKEN")
    if (_env("NDWATCH_BACKUP_TRIGGER", "on") or "on").lower() in ("0", "off", "false", "no"):
        notes.append("Backup trigger check turned off (NDWATCH_BACKUP_TRIGGER=off).")
    elif repo and gh:
        try:
            w = backup_trigger_warning(last_backup_dispatch(repo, gh, client), now)
            if w and not any(x.key == "token" for x in warnings):
                warnings.append(w)
        except Exception as exc:  # GitHub API hiccup: say so, do not alarm
            notes.append(f"Could not check the backup trigger: {type(exc).__name__}")
    else:
        notes.append("Backup trigger not checked (runs only inside GitHub Actions).")

    key, project = _env("NEON_API_KEY"), _env("NEON_PROJECT_ID")
    if key and project:
        try:
            warnings += neon_warnings(fetch_neon_usage(key, project, client), now)
        except Exception as exc:
            notes.append(f"Could not read Neon usage: {type(exc).__name__}")
    else:
        notes.append("Neon usage not checked (add secrets NEON_API_KEY and NEON_PROJECT_ID to enable).")
    return warnings, notes


def issue_markdown(warnings: list[Warning_]) -> tuple[str, str]:
    title = warnings[0].title if len(warnings) == 1 else f"{warnings[0].title} (and {len(warnings) - 1} more)"
    body = "\n\n".join(f"### {w.title}\n\n{w.detail}" for w in warnings)
    body += ("\n\n---\nOpened automatically by the health check. Close this issue once it is handled; "
             "a new one opens if the problem comes back.")
    return title, body
