"""Housekeeping warnings: token renewal, silent backup trigger, Neon free-plan usage (no network)."""

from __future__ import annotations

from datetime import date, datetime

import httpx
import pytest

from ndwatch.usage import (
    NeonUsage,
    backup_trigger_warning,
    fetch_neon_usage,
    housekeeping_warnings,
    issue_markdown,
    last_backup_dispatch,
    neon_warnings,
    storage_warning,
    token_warning,
)

NOW = datetime(2027, 1, 20, 12, 0)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ["NDWATCH_BACKUP_TOKEN_EXPIRES", "NDWATCH_BACKUP_TRIGGER", "NEON_API_KEY", "NEON_PROJECT_ID",
              "GITHUB_REPOSITORY", "GITHUB_TOKEN", "NDWATCH_USAGE_WARN_PCT", "NDWATCH_NEON_TRANSFER_LIMIT_GB",
              "NDWATCH_STORAGE_LIMIT_MB"]:
        monkeypatch.delenv(k, raising=False)


def test_token_reminder_two_weeks_ahead():
    assert token_warning(None, date(2027, 1, 1)) is None
    assert token_warning(date(2027, 3, 1), date(2027, 1, 1)) is None
    w = token_warning(date(2027, 1, 10), date(2027, 1, 1))
    assert w.title == "Renew the cron-job.org GitHub token (expires in 9 days)" and "Regenerate" in w.detail
    assert "has expired" in token_warning(date(2027, 1, 10), date(2027, 1, 11)).title


def test_silent_backup_trigger():
    assert backup_trigger_warning(datetime(2027, 1, 20, 9, 30), NOW) is None
    assert backup_trigger_warning(datetime(2027, 1, 20, 1, 0), NOW).title == "The hourly backup trigger has been silent for 11 hours"
    assert backup_trigger_warning(None, NOW).key == "backup"


def test_neon_usage_thresholds_and_pace():
    start, end = datetime(2027, 1, 1), datetime(2027, 2, 1)
    # 1 GB of 5 GB after 19 of 31 days: fine.
    assert neon_warnings(NeonUsage(1_000_000_000, 3600, start, end), NOW) == []
    # 3.6 GB = 72%: warn.
    w = neon_warnings(NeonUsage(3_600_000_000, 3600, start, end), NOW)
    assert [x.key for x in w] == ["transfer"] and "72%" in w[0].title
    # 2 GB after only 7 days: 40% now, but on pace for ~177%.
    w = neon_warnings(NeonUsage(2_000_000_000, 0, start, end), datetime(2027, 1, 8))
    assert w and "on pace" in w[0].title and "177%" in w[0].detail
    # Compute: 80 of 100 hours.
    assert [x.key for x in neon_warnings(NeonUsage(0, 80 * 3600, start, end), NOW)] == ["compute"]


def test_limits_can_be_changed(monkeypatch):
    monkeypatch.setenv("NDWATCH_NEON_TRANSFER_LIMIT_GB", "10")
    start, end = datetime(2027, 1, 1), datetime(2027, 2, 1)
    assert neon_warnings(NeonUsage(3_600_000_000, 0, start, end), NOW) == []
    assert storage_warning(300) is None and storage_warning(420).key == "storage"
    monkeypatch.setenv("NDWATCH_STORAGE_LIMIT_MB", "1024")
    assert storage_warning(420) is None


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_reads_neon_and_github_apis():
    def handler(request: httpx.Request):
        if request.url.host == "console.neon.tech":
            assert request.headers["authorization"] == "Bearer neon-key"
            return httpx.Response(200, json={"project": {
                "data_transfer_bytes": 4_200_000_000, "compute_time_seconds": 7200,
                "consumption_period_start": "2027-01-01T00:00:00Z", "consumption_period_end": "2027-02-01T00:00:00Z"}})
        assert request.url.params["event"] == "workflow_dispatch"
        return httpx.Response(200, json={"workflow_runs": [{"created_at": "2027-01-20T11:23:05Z"}]})

    u = fetch_neon_usage("neon-key", "proj-1", _client(handler))
    assert u.transfer_bytes == 4_200_000_000 and u.period_end == datetime(2027, 2, 1)
    assert last_backup_dispatch("o/r", "t", _client(handler)) == datetime(2027, 1, 20, 11, 23, 5)


def test_everything_together(monkeypatch):
    monkeypatch.setenv("NDWATCH_BACKUP_TOKEN_EXPIRES", "2027-01-25")
    monkeypatch.setenv("NEON_API_KEY", "k")
    monkeypatch.setenv("NEON_PROJECT_ID", "p")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")

    def handler(request):
        if request.url.host == "console.neon.tech":
            return httpx.Response(200, json={"project": {"data_transfer_bytes": 4_000_000_000}})
        return httpx.Response(200, json={"workflow_runs": [{"created_at": "2027-01-20T11:23:05Z"}]})

    warnings, notes = housekeeping_warnings(50, NOW, _client(handler))
    assert [w.key for w in warnings] == ["token", "transfer"]
    title, body = issue_markdown(warnings)
    assert title.startswith("Renew the cron-job.org GitHub token (expires in 5 days) (and 1 more)")
    assert "### Neon network transfer" in body


def test_missing_settings_are_notes_not_alarms():
    warnings, notes = housekeeping_warnings(None, NOW)
    assert warnings == []
    assert any("NEON_API_KEY" in n for n in notes) and any("NDWATCH_BACKUP_TOKEN_EXPIRES" in n for n in notes)


def test_neon_api_error_is_a_note(monkeypatch):
    monkeypatch.setenv("NEON_API_KEY", "k")
    monkeypatch.setenv("NEON_PROJECT_ID", "p")
    warnings, notes = housekeeping_warnings(None, NOW, _client(lambda r: httpx.Response(401)))
    assert warnings == [] and any("Could not read Neon usage" in n for n in notes)
