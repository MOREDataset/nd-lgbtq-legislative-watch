"""House and Senate daily floor calendars, checked against REAL 2025 calendars.

tests/fixtures/floor_calendars holds unmodified official files downloaded on
2026-12-16 by the "Collect source samples" workflow: the 2025 Regular Session's
"Printable Daily Calendars" list, the (still empty) 2027 list, and four calendars
(House day 33, Senate day 33, House day 70, and the extra House calendar of day 57).
"""

from __future__ import annotations

import dataclasses
import gzip
from datetime import date, datetime, time
from pathlib import Path

import pytest
from sqlalchemy import select

from ndwatch.config import Settings
from ndwatch.db.schema import Bill, Event, FloorCalendar, FloorCalendarItem, Session
from ndwatch.floor import collect_floor_calendars
from ndwatch.monitor import CycleReport, run_cycle
from ndwatch.sources.calendars import (
    explain_order,
    find_report_links,
    parse_calendar_report,
    parse_report_url,
    report_url,
)
from ndwatch.sources.http import FetchResult, ReplayFetcher
from ndwatch.sources.pages import extract_pdf_text
from ndwatch.ui import data as D

HERE = Path(__file__).parent / "fixtures"
CAL = HERE / "floor_calendars"
BASE = "https://ndlegis.gov/assembly/69-2025/regular/calendar-reports/"


def _file(name: str) -> bytes:
    return gzip.decompress((CAL / name).read_bytes())


def _report(name: str):
    return parse_calendar_report(extract_pdf_text(_file(name)).text)


def test_house_calendar_day_33():
    r = _report("ndlegis.gov%2Fassembly%2F69-2025%2Fregular%2Fcalendar-reports%2Fhr-calendar-report-33.pdf.gz")
    assert (r.chamber, r.day, r.cal_date, r.starts_at) == ("H", 33, date(2025, 2, 24), time(10, 0))
    hb1430 = next(i for i in r.items if i.bill == "HB 1430")
    assert hb1430.order_number == 6 and hb1430.order_name == "Consideration of Amendments"
    assert (hb1430.committee, hb1430.recommendation, hb1430.committee_vote) == ("HUMSER", "Do Pass", "8-4-1")
    assert " ".join(hb1430.people) == "VanWinkle Bolinske"
    orders = {i.order_number for i in r.items}
    assert orders == {6, 10, 11}  # amendments, consent calendar, second reading


def test_senate_calendar_flags_and_two_floor_sessions():
    r = _report("ndlegis.gov%2Fassembly%2F69-2025%2Fregular%2Fcalendar-reports%2Fsr-calendar-report-33.pdf.gz")
    assert r.chamber == "S" and r.starts_at == time(10, 0)  # "10:00 AM • 03:00 PM": the first
    sb2392 = next(i for i in r.items if i.bill == "SB 2392")
    assert sb2392.carried_over and not sb2392.amended
    assert (sb2392.order_number, sb2392.recommendation, sb2392.committee_vote) == (11, "Do Not Pass", "6-0-0")
    hb1090 = next(i for i in r.items if i.bill == "HB 1090")
    assert hb1090.emergency and hb1090.order_name == "Second Reading of Other Chamber Bills"


def test_extra_afternoon_calendar_and_conference_committees():
    r = _report("ndlegis.gov%2Fapi%2Fassembly%2F69-2025%2Fregular%2Fcalendar-reports%2Fhr-calendar-report-57-01.pdf.gz")
    assert r.day == 57 and r.cal_date == date(2025, 4, 8) and r.starts_at == time(13, 0)
    sb2033 = next(i for i in r.items if i.bill == "SB 2033" and i.order_number == 14)
    assert sb2033.amended and sb2033.emergency and sb2033.carried_over and sb2033.comment == "FN + EM"
    late = _report("ndlegis.gov%2Fassembly%2F69-2025%2Fregular%2Fcalendar-reports%2Fhr-calendar-report-70.pdf.gz")
    conf = [i for i in late.items if i.order_name == "Conference Committees"]
    assert conf and all(i.recommendation is None for i in conf)
    # Tables repeated on "Addendum" pages are kept once.
    assert len([i for i in late.items if i.bill == "HB 1540"]) == 1


def test_official_list_of_daily_calendars():
    html = _file("ndlegis.gov%2Fassembly%2F69-2025%2Fregular%2Fcalendar-reports%2Fcalendar-reports.html.gz").decode()
    links = find_report_links(html, BASE + "calendar-reports.html")
    assert len(links) == 148
    assert links[0] == BASE + "hr-calendar-report-01.pdf"
    assert {parse_report_url(u)[0] for u in links} == {"H", "S"}
    empty = _file("ndlegis.gov%2Fassembly%2F70-2027%2Fregular%2Fcalendar-reports%2Fcalendar-reports.html.gz").decode()
    assert find_report_links(empty, "https://ndlegis.gov/assembly/70-2027/regular/calendar-reports/calendar-reports.html") == []
    assert report_url("70-2027", "regular", "S", 3) == "https://ndlegis.gov/assembly/70-2027/regular/calendar-reports/sr-calendar-report-03.pdf"
    assert parse_report_url(report_url("69-2025", "regular", "H", 57, 1)) == ("H", 57, 1)


def test_plain_language_orders():
    text, final = explain_order(11, "Second Reading of Bills and Resolutions", "H")
    assert final and "vote on whether it passes the House" in text
    text, final = explain_order(6, "Consideration of Amendments", "S")
    assert not final and "not yet the vote on passing" in text


# ------------------------------------------------------------------ end to end


class SessionFetcher:
    """2025 bills from tests/fixtures/historical, plus a calendar list naming three real calendars."""

    INDEX = BASE + "calendar-reports.html"

    def __init__(self):
        self.hist = ReplayFetcher(HERE / "historical")
        self.cal = ReplayFetcher(CAL)

    def get(self, url):
        if url == self.INDEX:
            html = "".join(f'<a href="./{n}">x</a>' for n in
                           ["hr-calendar-report-33.pdf", "sr-calendar-report-33.pdf", "hr-calendar-report-70.pdf"])
            return FetchResult(url=url, ok=True, status=200, content=html.encode(), fetched_at=datetime.now())
        r = self.cal.get(url)
        return r if r.ok else self.hist.get(url)


@pytest.fixture
def loaded(factory):
    settings = dataclasses.replace(Settings(), request_interval=0, max_retries=0, signals_enabled=False)
    run_cycle(factory, SessionFetcher(), settings, force=True, only_assemblies=["69-2025"])
    with factory() as db:  # pretend the 2025 session is in progress, before these bills were decided
        db.get(Session, "202501").current = True
        for uid in ("202501:HB1430", "202501:SB2392"):
            db.get(Bill, uid).outcome = None
        db.commit()
    return factory


def test_calendars_are_stored_and_announced(loaded):
    factory = loaded
    report = CycleReport(run_id=0, status="ok", mode=None)
    now = datetime(2025, 2, 23, 18, 0)  # the evening before day 33 (UTC)
    collect_floor_calendars(factory, SessionFetcher(), report, now=now)
    assert not report.errors, report.errors
    with factory() as db:
        cals = {c.id: c for c in db.scalars(select(FloorCalendar))}
        assert set(cals) == {"202501:H:33", "202501:S:33", "202501:H:70"}
        assert cals["202501:H:33"].starts_at == datetime(2025, 2, 24, 16, 0)  # 10:00 AM CST
        assert db.scalar(select(FloorCalendarItem).where(FloorCalendarItem.bill_uid == "202501:HB1430")).order_number == 6
        ev = {e.bill_uid: e for e in db.scalars(select(Event).where(Event.kind == "floor_calendar"))}
        # HB 1430: amendments only, not the final vote.
        assert ev["202501:HB1430"].importance == 2 and "expected to vote on passing" not in ev["202501:HB1430"].title
        assert not ev["202501:HB1430"].backfill
        # SB 2392 is marked "carried over"; nothing announced it the day before, so it is announced once.
        assert ev["202501:SB2392"].importance == 3
        assert "Senate floor calendar for Mon, Feb 24, 2025" in ev["202501:SB2392"].title
        n = db.query(Event).count()
    # A second run with unchanged calendars adds nothing.
    collect_floor_calendars(factory, SessionFetcher(), CycleReport(run_id=0, status="ok", mode=None), now=now)
    with factory() as db:
        assert db.query(Event).count() == n
        upcoming = D.upcoming_floor(db, {"202501:HB1430", "202501:SB2392"}, now=now)
        assert {u["bill"] for u in upcoming} == {"HB 1430", "SB 2392"}
        assert next(u for u in upcoming if u["bill"] == "SB 2392")["final"]
        assert all(u["meaning"] for u in upcoming)


def test_nothing_fetched_between_sessions(factory):
    report = CycleReport(run_id=0, status="ok", mode=None)
    collect_floor_calendars(factory, SessionFetcher(), report)
    assert "Floor calendars: no session in progress" in report.notes
